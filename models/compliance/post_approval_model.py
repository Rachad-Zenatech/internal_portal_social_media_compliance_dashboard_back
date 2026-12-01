"""The suggestion window following the first approval of a post."""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel


class PostApprovalSuggestionFields(BaseModel):
    # Opens the creator workspace; individual write actions still enforce the deadline.
    can_join_live_review: bool = False
    review_decision_pending: bool = False
    suggestions_until: Optional[datetime] = None
    can_suggest_after_approval: bool = False


class PublishingAccess(BaseModel):
    can_publish: bool
    suggestions_until: Optional[datetime] = None
    message: Optional[str] = None
