"""Short renewable post-wide editing lease; reading and suggestion replies stay available."""
import json
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from postgresql_db.database import get_pool
from .text_suggestion_access import may_suggest_text as may_edit_text
from .creator_review_text import may_edit

LEASE_SECONDS = 90


def active_session(row, now=None):
    value = row.get("review_text_edit_session") or {}
    value = json.loads(value) if isinstance(value, str) else value
    expires = value.get("expires_at")
    if not expires or datetime.fromisoformat(expires) <= (now or datetime.now(timezone.utc)):
        return None
    return value


def public_session(row):
    value = active_session(row)
    return {key: value[key] for key in ("owner_id", "owner_name", "expires_at")} if value else None


def require_session(row, user_id, session_id):
    value = active_session(row)
    if not value or value["owner_id"] != str(user_id) or value["session_id"] != str(session_id):
        who = value["owner_name"] if value else None
        message = f"{who} is editing this text. You can read and reply to suggestions while you wait." if who else "Your editing session ended. Copy your draft, then reopen Edit text."
        raise HTTPException(423, message)


def require_finished(row):
    value = active_session(row)
    if value:
        raise HTTPException(423, f"{value['owner_name']} is editing this text. Wait for them to save or cancel before recording a decision. You can still reply to suggestions.")


async def change_session(submission_id, user_id, data):
    from . import submission_service as subs
    from .text_suggestion_service import state_for
    from .post_text_review import require_same_assignment
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            require_same_assignment(visible, row)
            current = active_session(row)
            owns = current and current["owner_id"] == str(user_id) and current["session_id"] == str(data.session_id)
            if data.action == "release":
                value = None if owns else current
            else:
                if not may_edit(row, user_id) and not await may_edit_text(row, user_id, conn):
                    raise HTTPException(403, "Text suggestions are closed or you do not have reviewer access.")
                if data.action == "renew" or current:
                    require_session(row, user_id, data.session_id)
                name = await conn.fetchval("SELECT full_name FROM users WHERE id=$1", user_id)
                value = dict(owner_id=str(user_id), owner_name=name or "Another reviewer", session_id=str(data.session_id),
                             expires_at=(datetime.now(timezone.utc) + timedelta(seconds=LEASE_SECONDS)).isoformat())
            await conn.execute("UPDATE content_submissions SET review_text_edit_session=$2::jsonb WHERE id=$1", submission_id,
                               json.dumps(value) if value else None)
            return await state_for(conn, dict(row, review_text_edit_session=value), user_id, data.platform)
