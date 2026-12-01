"""Creator-only text updates during live review; media and workflow remain locked."""
import json
from uuid import uuid4
from fastapi import HTTPException
from postgresql_db.database import get_pool
from .review_handoff import should_hold
from . import text_suggestion_diff as rich


def may_edit(row, user_id):
    return row["created_by"] == user_id and row["status"] == "IN_REVIEW" and should_hold(row)


def may_decide(row, user_id):
    return row["created_by"] == user_id and (row["status"] == "CHANGES_REQUESTED" or may_edit(row, user_id))


def require_workflow_released(row, user_id):
    if row["created_by"] == user_id and row["status"] == "IN_REVIEW":
        raise HTTPException(409, "Compliance, sentiment and publishing unlock when the review window is complete. You can edit text and respond to suggestions now.")


def rebase_pending(row, items, platform, before, after, user_id):
    from .text_suggestion_alternatives import rebase_after_accept
    pending = [item for item in items if item["status"] == "PENDING"
               and item["version"] == row["current_version"] and item["platform"] == platform]
    current = before
    for change in sorted(rich.diff(before, after), key=lambda item: item["start"], reverse=True):
        updated = current[:change["start"]] + change["after_html"] + current[change["end"]:]
        rebase_after_accept(current, updated, dict(change, id="creator-edit:" + str(uuid4())), pending)
        current = updated
    for item in pending:
        if item["status"] == "ACCEPTED":
            item.update(resolved_by=str(user_id), resolution_note="Included in the creator's text update.")


async def save_text(submission_id, user_id, data):
    from . import submission_service as subs
    from .post_text_review import require_same_assignment
    from .text_edit_session import require_session
    from .text_suggestion_service import document_for, items_for, require_revision, state_for
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            require_same_assignment(visible, row)
            if not may_edit(row, user_id):
                raise HTTPException(403, "Only the creator can edit post text during the open review window.")
            require_session(row, user_id, data.edit_session)
            _, before = document_for(row, data.platform)
            require_revision(row, before, data.platform, data.revision)
            after = rich.canonical(data.text, data.html)
            text = rich.plain(after)
            if not text.strip() or " ".join(text.split()) != " ".join(data.text.split()):
                raise HTTPException(422, "Keep some text and make sure the formatting matches the wording.")
            updated, items = dict(row), items_for(row)
            if before != after:
                rebase_pending(row, items, data.platform, before, after, user_id)
                if data.platform:
                    captions = subs._platform_captions(row)
                    captions[data.platform] = text
                    await conn.execute("UPDATE content_submissions SET platform_captions=$2::jsonb WHERE id=$1", submission_id, json.dumps(captions))
                    updated["platform_captions"] = captions
                else:
                    await conn.execute("UPDATE content_submissions SET caption_text=$2, caption_html=$3 WHERE id=$1", submission_id, text, after)
                    updated.update(caption_text=text, caption_html=after)
                await conn.execute("""UPDATE content_submissions SET updated_by=$2, updated_at=clock_timestamp(),
                    content_edited_at=clock_timestamp(), latest_check=NULL WHERE id=$1""", submission_id, user_id)
                await subs._add_event(conn, submission_id, "CREATOR_REVIEW_TEXT_EDITED", "Creator updated text during review", user_id,
                                      {"version": row["current_version"], "platform": data.platform,
                                       "before_html": before, "after_html": after, "before": rich.plain(before), "after": text})
            await conn.execute("UPDATE content_submissions SET review_text_suggestions=$2::jsonb, review_text_edit_session=NULL WHERE id=$1",
                               submission_id, json.dumps(items))
            updated.update(review_text_suggestions=items, review_text_edit_session=None)
            return await state_for(conn, updated, user_id, data.platform)
