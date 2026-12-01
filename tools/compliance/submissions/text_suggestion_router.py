"""Persist individual reviewer suggestions and creator decisions."""
from typing import Annotated
from uuid import UUID
from fastapi import APIRouter, Depends
from models.compliance.text_suggestion_model import TextSuggestionSave, TextSuggestionDecision, TextSuggestionState
from models.compliance.text_suggestion_model import TextEditSessionRequest, TextSuggestionReply, TextSuggestionHistoryRequest
from services.compliance.submissions import text_edit_session, text_suggestion_discussion
from services.compliance.submissions import text_suggestion_service as service
from services.shared.auth.auth_service import get_current_user_id_dependency

router = APIRouter()
CurrentUser = Annotated[UUID, Depends(get_current_user_id_dependency)]


@router.get("/{submission_id}/text-suggestions", response_model=TextSuggestionState)
async def get_suggestions(submission_id: UUID, user_id: CurrentUser, platform: str | None = None):
    return await service.get_state(submission_id, user_id, platform)


@router.post("/{submission_id}/text-suggestions", response_model=TextSuggestionState)
async def suggest_text(submission_id: UUID, user_id: CurrentUser, data: TextSuggestionSave):
    return await service.save_suggestions(submission_id, user_id, data)


@router.patch("/{submission_id}/text-suggestions/{suggestion_id}", response_model=TextSuggestionState)
async def decide_suggestion(submission_id: UUID, suggestion_id: UUID, user_id: CurrentUser, data: TextSuggestionDecision):
    return await service.resolve_suggestion(submission_id, suggestion_id, user_id, data)


@router.post("/{submission_id}/text-edit-session", response_model=TextSuggestionState)
async def edit_session(submission_id: UUID, user_id: CurrentUser, data: TextEditSessionRequest):
    return await text_edit_session.change_session(submission_id, user_id, data)


@router.patch("/{submission_id}/review-text", response_model=TextSuggestionState)
async def save_creator_text(submission_id: UUID, user_id: CurrentUser, data: TextSuggestionSave):
    from services.compliance.submissions.creator_text_edit import save_text
    return await save_text(submission_id, user_id, data)


@router.post("/{submission_id}/text-suggestions/{suggestion_id}/replies", response_model=TextSuggestionState)
async def reply_to_suggestion(submission_id: UUID, suggestion_id: UUID, user_id: CurrentUser, data: TextSuggestionReply):
    return await text_suggestion_discussion.add_reply(submission_id, suggestion_id, user_id, data)


@router.put("/{submission_id}/review-text", response_model=TextSuggestionState)
async def update_creator_review_text(submission_id: UUID, user_id: CurrentUser, data: TextSuggestionSave):
    from services.compliance.submissions.creator_review_text import save_text
    return await save_text(submission_id, user_id, data)


@router.post("/{submission_id}/text-suggestion-history", response_model=TextSuggestionState)
async def change_suggestion_history(submission_id: UUID, user_id: CurrentUser, data: TextSuggestionHistoryRequest):
    from services.compliance.submissions.text_suggestion_history import change
    return await change(submission_id, user_id, data)
