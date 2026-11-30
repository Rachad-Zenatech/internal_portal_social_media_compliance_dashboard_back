"""Proposals use the feedback window; they never grant direct content-editing access."""
from fastapi import HTTPException
from .post_approval_suggestions import require_comment


async def may_suggest_text(row, user_id, conn=None):
    if row["created_by"] == user_id:
        return False
    try:
        await require_comment(row, user_id, conn)
    except HTTPException as error:
        if error.status_code == 403:
            return False
        raise
    return True
