"""Per-change reviewer suggestions; creators decide each change independently."""
from typing import Literal
from uuid import UUID
from pydantic import BaseModel, Field


class SuggestionGroup(BaseModel):
    before_start: int = Field(ge=0, le=400_000)
    before_end: int = Field(ge=0, le=400_000)
    after_start: int = Field(ge=0, le=400_000)
    after_end: int = Field(ge=0, le=400_000)


class TextSuggestionSave(BaseModel):
    revision: str
    text: str = Field(min_length=1, max_length=100_000)
    html: str | None = Field(default=None, max_length=400_000)
    platform: str | None = Field(default=None, max_length=40)
    edit_session: UUID | None = None
    groups: list[SuggestionGroup] = Field(default_factory=list, max_length=100)


class TextEditSessionRequest(BaseModel):
    session_id: UUID
    action: Literal["acquire", "renew", "release"]
    platform: str | None = Field(default=None, max_length=40)


class TextSuggestionReply(BaseModel):
    client_id: UUID
    text: str = Field(min_length=1, max_length=5000)


class TextSuggestionDecision(BaseModel):
    revision: str
    decision: Literal["ACCEPTED", "REJECTED", "WITHDRAWN"]


class TextSuggestionHistoryRequest(BaseModel):
    revision: str
    action: Literal["UNDO", "REDO"]


class TextSuggestionState(BaseModel):
    text: str
    html: str
    revision: str
    platform: str | None
    platforms: list[str]
    can_suggest: bool
    can_resolve: bool
    can_undo: bool = False
    can_redo: bool = False
    history_revision: str | None = None
    can_edit_text: bool = False
    can_reply: bool = False
    editing: dict | None = None
    pending_count: int = 0
    suggestions: list[dict]
