"""Shared review-comment query and serialization for active and archived feedback."""
from typing import Any, Dict
from uuid import UUID
from models.compliance.review_comment_model import ReviewComment


def _comment_out(r: Dict[str, Any], viewer: UUID, viewer_is_super: bool) -> ReviewComment:
    return ReviewComment(
        id=r["id"],
        submission_id=r["submission_id"],
        version_number=r["version_number"],
        category=r["category"],
        body=r["body"],
        start_sec=float(r["start_sec"]) if r["start_sec"] is not None else None,
        end_sec=float(r["end_sec"]) if r["end_sec"] is not None else None,
        file_id=r.get("file_id"),
        region_x=r.get("region_x"), region_y=r.get("region_y"), region_w=r.get("region_w"), region_h=r.get("region_h"),
        author_id=r["author_id"],
        author_name=r.get("author_name"),
        # Stored when written; older comments fall back to "anyone but the creator".
        from_reviewer=r["from_reviewer"] if r.get("from_reviewer") is not None else r["author_id"] != r["submission_created_by"],
        resolved_at=r["resolved_at"],
        resolved_by_name=r.get("resolved_by_name"),
        created_at=r["created_at"],
        deleted_at=r.get("deleted_at"), can_delete=not r.get("deleted_at") and (r["author_id"] == viewer or viewer_is_super),
        reply_to_id=r.get("reply_to_id"),
        reply_to_author=r.get("reply_to_author"),
        reply_to_body=r.get("reply_to_body"),
    )


_COMMENT_SELECT = """
    SELECT c.*, s.created_by AS submission_created_by, a.full_name AS author_name, rb.full_name AS resolved_by_name,
           CASE WHEN p.deleted_at IS NULL THEN p.body END AS reply_to_body, pa.full_name AS reply_to_author
    FROM content_review_comments c
    JOIN content_submissions s ON s.id = c.submission_id
    LEFT JOIN users a ON a.id = c.author_id
    LEFT JOIN users rb ON rb.id = c.resolved_by
    LEFT JOIN content_review_comments p ON p.id = c.reply_to_id
    LEFT JOIN users pa ON pa.id = p.author_id
"""
