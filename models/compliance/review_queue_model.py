"""Review queue filters, including the timed feedback workflow and legacy API tabs."""
from typing import Literal

from pydantic import BaseModel

QueueTab = Literal["review", "sent_back", "done", "awaiting_feedback", "feedback_complete"]


class ReviewQueueCounts(BaseModel):
    review: int = 0
    sent_back: int = 0
    done: int = 0
    awaiting_feedback: int = 0
    feedback_complete: int = 0
    scripts: int = 0
    scripts_sent_back: int = 0
    scripts_done: int = 0
