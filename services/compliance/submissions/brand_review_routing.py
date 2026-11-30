"""Automatically include a brand's managers and constrain optional reviewer choices to their teams."""
from fastapi import HTTPException

from models.compliance.review_routing_model import BrandReviewRouting, ManagerReviewGroup
from models.compliance.submission_model import ReviewerOption
from postgresql_db.database import fetch_all
from services.compliance.submissions.review_hierarchy_service import managed_reviewers_sql


async def manager_rows(brand_codes):
    if not brand_codes:
        return []
    return await fetch_all("""
        SELECT DISTINCT u.id, u.full_name, u.email, u.is_super_admin,
               """ + managed_reviewers_sql("u.id") + """ AS reviewer_ids
        FROM users u JOIN user_roles ur ON ur.user_id = u.id
        JOIN roles r ON r.id = ur.role_id
        WHERE u.is_active AND u.deleted_at IS NULL AND ur.is_active
          AND r.code = 'MANAGER' AND r.is_active AND r.deleted_at IS NULL
          AND EXISTS (SELECT 1 FROM user_brands ub JOIN brands b ON b.code = ub.brand_code
              WHERE ub.user_id = u.id AND ub.brand_code = ANY($1::text[]) AND b.is_active)
          AND EXISTS (SELECT 1 FROM role_permission_groups rpg
              JOIN permission_groups g ON g.id = rpg.permission_group_id
              WHERE rpg.role_id = r.id AND g.code IN ('CONTENT_REVIEW_PUBLISH', 'CONTENT_REVIEW_SUGGEST'))
        ORDER BY u.full_name, u.email
    """, list(dict.fromkeys(brand_codes)))


async def options(user_id, brand_codes):
    from services.compliance.submissions import submission_service as subs

    managers = await manager_rows(brand_codes)
    if not managers:
        return BrandReviewRouting()
    candidates = await subs.reviewer_options(user_id, brand_codes)
    manager_ids = {row["id"] for row in managers}
    return BrandReviewRouting(groups=[ManagerReviewGroup(
        manager=ReviewerOption(id=row["id"], name=row["full_name"] or row["email"],
                               email=row["email"], is_super_admin=bool(row["is_super_admin"])),
        reviewers=[person for person in candidates
                   if person.id in set(row["reviewer_ids"]) and person.id not in manager_ids],
    ) for row in managers])


def recipient_ids(routing, selected_ids):
    if not routing.groups:
        raise HTTPException(422, detail={
            "message": "Assign an active Content Manager to this brand before sending the post for review.",
            "missing": ["reviewer_ids"],
        })
    managers = [group.manager.id for group in routing.groups]
    allowed = set(managers) | {person.id for group in routing.groups for person in group.reviewers}
    if set(selected_ids) - allowed:
        raise HTTPException(422, detail={
            "message": "Choose reviewers from the selected brand's Content Manager team.",
            "missing": ["reviewer_ids"],
        })
    return list(dict.fromkeys([*managers, *selected_ids]))
