"""Participant reply threads, serialized independently of the text editor's revision."""
import json
from datetime import datetime, timezone
from fastapi import HTTPException
from postgresql_db.database import get_pool
from .text_suggestion_access import may_suggest_text as may_edit_text


async def may_reply(row, user_id, conn):
    from . import submission_service as subs
    if row["status"] == "IN_REVIEW":
        from .creator_review_text import may_edit
        return may_edit(row, user_id) or await may_edit_text(row, user_id, conn)
    if row["status"] == "CHANGES_REQUESTED":
        return row["created_by"] == user_id
    return False


async def add_reply(submission_id, suggestion_id, user_id, data):
    from . import submission_service as subs
    from .text_suggestion_service import items_for, state_for
    from .post_text_review import require_same_assignment
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    text = data.text.strip()
    if not text:
        raise HTTPException(422, "Write a reply before posting.")
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            require_same_assignment(visible, row)
            if not await may_reply(row, user_id, conn):
                raise HTTPException(403, "Replies are closed or you do not have access to this discussion.")
            items = items_for(row)
            from .text_suggestion_legacy_groups import matches
            item = next((s for s in items if matches(s, suggestion_id) and s["version"] == row["current_version"]), None)
            if not item:
                raise HTTPException(404, "Suggestion not found for this review round.")
            replies = item.setdefault("replies", [])
            existing = next((reply for reply in replies if reply["id"] == str(data.client_id)), None)
            if existing and (existing["author_id"] != str(user_id) or existing["text"] != text):
                raise HTTPException(409, "This reply was already posted. Refresh the discussion.")
            if not existing:
                name = await conn.fetchval("SELECT full_name FROM users WHERE id=$1", user_id)
                replies.append(dict(id=str(data.client_id), author_id=str(user_id), author_name=name or "Reviewer",
                                    text=text, created_at=datetime.now(timezone.utc).isoformat()))
                await conn.execute("UPDATE content_submissions SET review_text_suggestions=$2::jsonb WHERE id=$1", submission_id, json.dumps(items))
                await subs._add_event(conn, submission_id, "TEXT_SUGGESTION_REPLIED", "Replied to a text suggestion", user_id,
                                      {"version": row["current_version"], "suggestion_id": item["id"], "reply_id": str(data.client_id)})
            return await state_for(conn, dict(row, review_text_suggestions=items), user_id, item["platform"])
