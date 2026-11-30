"""Proposals use the feedback window; they never grant direct content-editing access."""
from .review_handoff import should_hold


async def may_suggest_text(row, user_id, conn=None):
    from . import submission_service as subs
    if row["status"] != "IN_REVIEW" or not should_hold(row):
        return False
    if row["created_by"] == user_id:
        return True
    return await subs._can_suggest(user_id)


def may_resolve_text(row, user_id):
    """Creators can apply individual text changes during feedback and final editing."""
    return row["created_by"] == user_id and row["status"] in ("IN_REVIEW", "CHANGES_REQUESTED")
