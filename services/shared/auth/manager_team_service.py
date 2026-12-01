"""Super Admin team assignment and live inherited reviewer brand access."""
from fastapi import HTTPException

from models.shared.manager_team_model import ManagerTeams, TeamPerson, TeamReviewer, UserBrandAccess
from postgresql_db.database import fetch_all, fetch_one, get_pool
from services.shared.auth import manager_team_policy as policy
from services.shared.auth.rbac_audit import log_audit
from services.shared.core.cache_service import emit_cache_invalidation


async def require_super_admin(conn, actor_id):
    row = await conn.fetchrow(policy.profile_query(), actor_id)
    if not row or not row['is_admin']:
        raise HTTPException(403, 'Only a Super Admin can manage reviewer teams and manager brands.')


async def get_scope(user_id):
    row = await fetch_one(policy.profile_query(), user_id)
    return policy.scope_of(row) if row else []


async def brand_access(user_id):
    row = await fetch_one(policy.profile_query(), user_id)
    if not row:
        raise HTTPException(404, 'Active user not found')
    brands = await fetch_all('SELECT code, name FROM brands WHERE is_active ORDER BY sort_order, name')
    scope = policy.scope_of(row)
    reviewer = policy.kind_of(row) == 'REVIEWER'
    return UserBrandAccess(
        kind=policy.kind_of(row), brand_codes=scope or [], all_brands=scope is None,
        brands=[dict(brand) for brand in brands],
        manager_id=row['review_manager_id'] if reviewer else None,
        manager_name=row['manager_name'] if reviewer and row['manager_valid'] else None,
    ).model_dump(mode='json')


async def require_brand_edit(conn, user_id, actor_id):
    row = await conn.fetchrow(policy.profile_query() + ' FOR UPDATE OF u', user_id)
    if not row:
        raise HTTPException(404, 'Active user not found')
    kind = policy.kind_of(row)
    if kind == 'REVIEWER':
        raise HTTPException(422, 'Reviewer brands are inherited. Assign a manager in Manager teams instead.')
    if kind in ('MANAGER', 'ADMIN'):
        await require_super_admin(conn, actor_id)


async def teams(actor_id):
    pool = get_pool()
    async with pool.acquire() as conn:
        await require_super_admin(conn, actor_id)
        rows = await conn.fetch(policy.profile_query('true') + ' ORDER BY coalesce(u.full_name, u.email), u.id')
        brands = await conn.fetch('SELECT code, name FROM brands WHERE is_active ORDER BY sort_order, name')
    managers, reviewers = [], []
    for row in rows:
        kind = policy.kind_of(row)
        person = dict(id=row['id'], name=row['full_name'] or row['email'], email=row['email'],
                      brand_codes=policy.scope_of(row) or [])
        if kind == 'MANAGER':
            managers.append(TeamPerson(**person))
        elif kind == 'REVIEWER':
            reviewers.append(TeamReviewer(**person, manager_id=row['review_manager_id']))
    return ManagerTeams(managers=managers, reviewers=reviewers, brands=[dict(brand) for brand in brands],
                        creator_count=sum(policy.kind_of(row) == 'CREATOR' for row in rows))


async def move_reviewer(reviewer_id, request, actor_id):
    pool = get_pool()
    async with pool.acquire() as conn:
        async with conn.transaction():
            await require_super_admin(conn, actor_id)
            row = await conn.fetchrow(policy.profile_query() + ' FOR UPDATE OF u', reviewer_id)
            if not row or policy.kind_of(row) != 'REVIEWER':
                raise HTTPException(422, 'Choose an active reviewer. Managers and creators cannot be team members.')
            if row['review_manager_id'] != request.expected_manager_id:
                raise HTTPException(409, 'This reviewer was moved by someone else. Refresh the teams and try again.')
            if request.manager_id == reviewer_id:
                raise HTTPException(422, 'A reviewer cannot manage themselves.')
            manager = None
            if request.manager_id:
                manager = await conn.fetchrow(policy.profile_query() + ' FOR UPDATE OF u', request.manager_id)
                if not manager or policy.kind_of(manager) != 'MANAGER':
                    raise HTTPException(422, 'Choose an active Content Manager.')
            if row['review_manager_id'] == request.manager_id:
                return {'saved': True}
            await conn.execute('UPDATE users SET review_manager_id=$2, updated_at=now(), updated_by=$3 WHERE id=$1',
                               reviewer_id, request.manager_id, actor_id)
            await log_audit(conn, actor_id, 'UPDATE', 'reviewer_team', reviewer_id,
                            {'manager_id': row['review_manager_id'], 'brands': policy.scope_of(row)},
                            {'manager_id': request.manager_id, 'brands': list(manager['direct_brands']) if manager else []})
    await emit_cache_invalidation(scope='permissions')
    return {'saved': True}
