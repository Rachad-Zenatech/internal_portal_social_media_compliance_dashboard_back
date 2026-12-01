"""Return posts to their creators automatically when the suggestion window closes."""
import logging
import asyncio
from datetime import datetime, timezone

from postgresql_db.database import get_pool

logger = logging.getLogger(__name__)


async def release_one(conn, row, now):
    from services.compliance.submissions import submission_service as subs
    # The legacy status is retained for creator editing and calendar compatibility.
    # No reviewer decision or resolved comment is required to finish this window.
    await conn.execute("""UPDATE content_submissions
        SET status = 'CHANGES_REQUESTED', publish_after_changes = true,
            due_at = NULL, due_kind = NULL, due_reminded_at = NULL,
            due_overdue_notified_at = NULL, review_text_edit_session = NULL, updated_at = NOW()
        WHERE id = $1""", row["id"])
    await conn.execute("""UPDATE content_review_jobs
        SET status = 'COMPLETED', completed_at = NOW()
        WHERE submission_id = $1 AND version_number = $2""", row["id"], row["current_version"])
    await subs._add_event(conn, row["id"], "REVIEW_HANDOFF_RELEASED",
                          "Suggestion deadline reached; creator can use or skip feedback and publish",
                          row["created_by"], {"version": row["current_version"],
                                               "status": "CHANGES_REQUESTED", "suggestion_only": True})
    return await conn.fetchrow("""INSERT INTO notifications
        (user_id, type, title, message, link_url, entity_type, entity_id, is_read, created_at)
        VALUES ($1, 'SUBMISSION', $2, $3, $4, 'content_submission', $5, false, NOW()) RETURNING *""",
        str(row["created_by"]), f"{row['reference_code']} feedback window complete",
        f"The feedback window for {row['title']} has ended. Read any suggestions, make changes if you choose, and publish when ready.",
        f"/submissions/{row['id']}", str(row["id"]))


async def release_due():
    notices = []
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            rows = await conn.fetch("""
                SELECT s.* FROM content_submissions s
                WHERE s.status = 'IN_REVIEW' AND s.deleted_at IS NULL
                  AND coalesce(s.approval_needed_by, s.due_at) <= NOW()
                ORDER BY coalesce(s.approval_needed_by, s.due_at), s.id
                LIMIT 50 FOR UPDATE OF s SKIP LOCKED
            """)
            for row in rows:
                notice = await release_one(conn, row, datetime.now(timezone.utc))
                if notice:
                    notices.append(notice)
    if notices:
        from services.notifications.notification_service import broadcaster
        from models.notifications.notification_model import NotificationResponse
        for notice in notices:
            try:
                broadcaster.broadcast(NotificationResponse(**dict(notice)))
            except Exception:
                logger.warning("Live review-handoff notice delivery failed", exc_info=True)
    return len(rows)


async def handoff_loop():
    """Release due decisions promptly and recover them after a server restart."""
    while True:
        try:
            await release_due()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Review handoff release failed; retrying")
        await asyncio.sleep(5)
