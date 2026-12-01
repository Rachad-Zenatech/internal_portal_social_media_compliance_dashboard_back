"""Brand Content Managers and the reviewers available below their roles."""
from pydantic import BaseModel, Field

from models.compliance.submission_model import ReviewerOption


class ManagerReviewGroup(BaseModel):
    manager: ReviewerOption
    reviewers: list[ReviewerOption] = Field(default_factory=list)


class BrandReviewRouting(BaseModel):
    groups: list[ManagerReviewGroup] = Field(default_factory=list)
