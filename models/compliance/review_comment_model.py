"""Read-only review comment responses, including archived feedback."""
from datetime import datetime
from typing import Optional
from uuid import UUID
from pydantic import BaseModel


class ReviewComment(BaseModel):
    id: UUID
    submission_id: UUID
    version_number: int
    category: str
    body: str
    start_sec: Optional[float] = None
    end_sec: Optional[float] = None
    file_id: Optional[UUID] = None
    region_x: Optional[float] = None
    region_y: Optional[float] = None
    region_w: Optional[float] = None
    region_h: Optional[float] = None
    author_id: Optional[UUID] = None
    author_name: Optional[str] = None
    # Written by a reviewer (rather than the creator replying).
    from_reviewer: bool = False
    deleted_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    resolved_by_name: Optional[str] = None
    created_at: datetime
    can_delete: bool = False
    # The comment this replies to, quoted above it: who wrote it and what it said (None once it was deleted).
    reply_to_id: Optional[UUID] = None
    reply_to_author: Optional[str] = None
    reply_to_body: Optional[str] = None
