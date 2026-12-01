"""Creator text-only saves during live review, using the existing lease and revision checks."""
import json
from uuid import uuid4

from fastapi import HTTPException

from postgresql_db.database import get_pool
from . import text_suggestion_diff as rich
from .review_handoff import should_hold
from .text_edit_session import require_session
from .text_suggestion_alternatives import intersects
from .text_suggestion_service import document_for, items_for, require_revision, state_for


def rebase_feedback(row, before, after, platform):
    items = items_for(row)
    changes = rich.diff(before, after)
    pending = [item for item in items if item["status"] == "PENDING" and item["version"] == row["current_version"]
               and item["platform"] == platform and item.get("document_hash") == rich.fingerprint(before)]
    safe = [item for item in pending if not any(intersects(item, change) for change in changes)]
    for item in pending:
        if item not in safe:
            item["resolution_note"] = "The creator edited this passage. Review the current text before updating this suggestion."
    current = before
    for change in reversed(changes):
        current = rich.apply_change(current, dict(change, id=str(uuid4())), safe)
    return items


async def persist_text(conn, row, user_id, platform, after):
    from . import submission_service as subs
    text = rich.plain(after)
    if platform:
        captions = subs._platform_captions(row)
        captions[platform] = text
        await conn.execute("""UPDATE content_submissions SET platform_captions=$2::jsonb, updated_by=$3,
            content_edited_at=clock_timestamp(), updated_at=clock_timestamp(), latest_check=NULL WHERE id=$1""",
                           row["id"], json.dumps(captions), user_id)
        row["platform_captions"] = captions
    else:
        await conn.execute("""UPDATE content_submissions SET caption_text=$2, caption_html=$3, updated_by=$4,
            content_edited_at=clock_timestamp(), updated_at=clock_timestamp(), latest_check=NULL WHERE id=$1""",
                           row["id"], text, after, user_id)
        row.update(caption_text=text, caption_html=after)


async def save_text(submission_id, user_id, data):
    from . import submission_service as subs
    from .post_text_review import require_same_assignment
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            require_same_assignment(visible, row)
            if row["created_by"] != user_id or row["status"] != "IN_REVIEW" or not should_hold(row):
                raise HTTPException(403, "Only the creator can edit post text while the feedback window is open.")
            require_session(row, user_id, data.edit_session)
            _, before = document_for(row, data.platform)
            require_revision(row, before, data.platform, data.revision)
            after = rich.canonical(data.text, data.html)
            if not rich.plain(after).strip() or " ".join(rich.plain(after).split()) != " ".join(data.text.split()):
                raise HTTPException(422, "Keep non-empty post text that matches its formatting.")
            updated = dict(row)
            if after != before:
                items = rebase_feedback(row, before, after, data.platform)
                await persist_text(conn, updated, user_id, data.platform, after)
                await conn.execute("UPDATE content_submissions SET review_text_suggestions=$2::jsonb WHERE id=$1",
                                   submission_id, json.dumps(items))
                updated["review_text_suggestions"] = items
                await subs._add_event(conn, submission_id, "CREATOR_TEXT_EDITED", "Creator updated post text during feedback", user_id,
                                      {"version": row["current_version"], "platform": data.platform,
                                       "before": rich.plain(before), "after": rich.plain(after),
                                       "before_html": before, "after_html": after})
            await conn.execute("UPDATE content_submissions SET review_text_edit_session=NULL WHERE id=$1", submission_id)
            updated["review_text_edit_session"] = None
            return await state_for(conn, updated, user_id, data.platform)
