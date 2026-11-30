"""SQL groups for feedback queues; legacy tabs remain available to existing clients."""

QUEUE_TAB_STATUSES = {
    "awaiting_feedback": ("IN_REVIEW",),
    "feedback_complete": ("CHANGES_REQUESTED", "APPROVED", "REJECTED"),
    "review": ("IN_REVIEW",),
    "sent_back": ("CHANGES_REQUESTED",),
    "done": ("APPROVED", "REJECTED"),
}
# Decided content stays in the Screener's Done tab this long; the Content Portal keeps everything.
DONE_DAYS = 30

# When the latest version was decided (approved or sent back), for the Done tab's window and order.
_DECIDED_AT = """(SELECT max(j.decided_at) FROM content_review_jobs j
                  WHERE j.submission_id = s.id AND j.version_number = s.current_version)"""

_QUEUE_ORDER = {
    # Overdue first, then the soonest due; anything without a deadline after, oldest submission first.
    "awaiting_feedback": "s.approval_needed_by ASC NULLS LAST, s.submitted_at ASC",
    "feedback_complete": "s.updated_at DESC",
    "review": "s.due_at ASC NULLS LAST, s.submitted_at ASC",
    "sent_back": "s.due_at ASC NULLS LAST, s.updated_at DESC",
    "done": "decided_at DESC NULLS LAST, s.updated_at DESC",
}


def _queue_filter(tab: str) -> str:
    statuses = ", ".join(f"'{st}'" for st in QUEUE_TAB_STATUSES[tab])
    if tab in ("awaiting_feedback", "feedback_complete"):
        return f"s.status IN ({statuses})"
    from .review_outcome import status_sql
    cond = f"{status_sql()} IN ({statuses})"
    if tab == "done":
        cond += f" AND COALESCE({_DECIDED_AT}, s.updated_at) >= NOW() - INTERVAL '{DONE_DAYS} days'"
    return cond


