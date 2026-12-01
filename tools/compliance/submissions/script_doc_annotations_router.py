"""Script document highlights & comments routes (proxied to Share Document as single source of truth)."""

from typing import Annotated, Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from services.compliance.evaluation import shared_script_annotations as svc
from services.shared.auth.auth_service import get_current_user_id_dependency

router = APIRouter()
CurrentUser = Annotated[UUID, Depends(get_current_user_id_dependency)]


class ScriptAnnotationCreate(BaseModel):
    quote: str = Field(default="", max_length=5000)
    start: int = Field(default=0, ge=0)
    text: str = Field(default="", max_length=10000)
    color: str = Field(default="#f59e0b", max_length=32)
    category: Optional[str] = Field(default=None, max_length=64)
    anchor: Optional[Dict[str, Any]] = None


class ScriptAnnotationUpdate(BaseModel):
    text: Optional[str] = Field(default=None, max_length=10000)
    color: Optional[str] = Field(default=None, max_length=32)
    resolved: Optional[bool] = None


class ScriptAnnotationReplyCreate(BaseModel):
    text: str = Field(min_length=1, max_length=10000)


@router.get("/{doc_id}/annotations")
async def list_script_annotations(doc_id: UUID, user_id: CurrentUser) -> List[Dict[str, Any]]:
    return await svc.list_notes(doc_id, user_id)


@router.post("/{doc_id}/annotations", status_code=201)
async def create_script_annotation(doc_id: UUID, req: ScriptAnnotationCreate, user_id: CurrentUser) -> Dict[str, Any]:
    return await svc.create_note(doc_id, user_id, req.model_dump())


@router.patch("/{doc_id}/annotations/{annotation_id}")
async def update_script_annotation(
    doc_id: UUID, annotation_id: str, req: ScriptAnnotationUpdate, user_id: CurrentUser
) -> Dict[str, Any]:
    return await svc.update_note(doc_id, user_id, annotation_id, req.model_dump(exclude_unset=True))


@router.delete("/{doc_id}/annotations/{annotation_id}")
async def delete_script_annotation(doc_id: UUID, annotation_id: str, user_id: CurrentUser) -> Dict[str, Any]:
    return await svc.delete_note(doc_id, user_id, annotation_id)


@router.post("/{doc_id}/annotations/{annotation_id}/replies", status_code=201)
async def create_script_annotation_reply(
    doc_id: UUID, annotation_id: str, req: ScriptAnnotationReplyCreate, user_id: CurrentUser
) -> Dict[str, Any]:
    return await svc.create_reply(doc_id, user_id, annotation_id, req.text)


@router.delete("/{doc_id}/annotations/{annotation_id}/replies/{reply_id}")
async def delete_script_annotation_reply(
    doc_id: UUID, annotation_id: str, reply_id: str, user_id: CurrentUser
) -> Dict[str, Any]:
    return await svc.delete_reply(doc_id, user_id, annotation_id, reply_id)
