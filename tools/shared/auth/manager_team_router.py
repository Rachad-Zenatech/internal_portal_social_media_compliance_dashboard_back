"""Explicit reviewer team endpoints; service authorization requires Super Admin."""
from uuid import UUID

from fastapi import APIRouter, Depends

from models.shared.manager_team_model import ManagerTeams, MoveReviewer
from services.shared.auth.auth_service import get_current_user_id_dependency
from services.shared.auth.manager_team_service import teams, move_reviewer

router = APIRouter(prefix='/configuration/reviewer-teams', tags=['Reviewer teams'])


@router.get('', response_model=ManagerTeams)
async def list_teams(actor_id: UUID = Depends(get_current_user_id_dependency)):
    return await teams(actor_id)


@router.put('/{reviewer_id}')
async def assign_reviewer(reviewer_id: UUID, request: MoveReviewer,
                          actor_id: UUID = Depends(get_current_user_id_dependency)):
    return await move_reviewer(reviewer_id, request, actor_id)
