"""Explicit reviewer teams; creators retain independent brand access."""
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class TeamBrand(BaseModel):
    code: str
    name: str


class TeamPerson(BaseModel):
    id: UUID
    name: str
    email: str
    brand_codes: list[str]


class TeamReviewer(TeamPerson):
    manager_id: UUID | None = None


class ManagerTeams(BaseModel):
    managers: list[TeamPerson]
    reviewers: list[TeamReviewer]
    brands: list[TeamBrand]
    creator_count: int = 0


class MoveReviewer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    manager_id: UUID | None
    expected_manager_id: UUID | None


class UserBrandAccess(BaseModel):
    brand_codes: list[str]
    brands: list[TeamBrand]
    kind: Literal["ADMIN", "MANAGER", "REVIEWER", "CREATOR"]
    all_brands: bool = False
    manager_id: UUID | None = None
    manager_name: str | None = None
