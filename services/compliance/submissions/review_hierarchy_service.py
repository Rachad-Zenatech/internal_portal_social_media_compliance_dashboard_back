"""Review access follows explicit manager teams and their inherited brands."""
import os


def _is_dev() -> bool:
    return os.getenv("APP_ENV", "development").strip().lower() != "production"


def _admin_codes() -> str:
    return "('SUPER_ADMIN', 'ADMIN')" if _is_dev() else "('SUPER_ADMIN')"


def _super_or_dev_admin_sql(user_param: str) -> str:
    return (
        f"EXISTS (SELECT 1 FROM users u WHERE u.id = {user_param} AND u.deleted_at IS NULL AND ("
        f"u.is_super_admin OR EXISTS ("
        f"SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id "
        f"WHERE ur.user_id = u.id AND ur.is_active = true AND r.is_active = true "
        f"AND r.deleted_at IS NULL AND r.code IN {_admin_codes()})))"
    )


def managed_reviewers_sql(user_param: str) -> str:
    """Only reviewers explicitly assigned to this active manager belong to their team."""
    from services.shared.auth.manager_team_policy import role_sql, reviewer_sql
    return f"""ARRAY(SELECT person.id FROM users person JOIN users manager ON manager.id = person.review_manager_id
        WHERE manager.id = {user_param} AND manager.is_active AND manager.deleted_at IS NULL
          AND {role_sql('manager', 'MANAGER')} AND person.is_active AND person.deleted_at IS NULL
          AND {reviewer_sql('person')} AND NOT {role_sql('person', 'MANAGER')})"""


def manager_access_sql(user_param: str) -> str:
    return f"(s.reviewer_ids && {managed_reviewers_sql(user_param)})"


def sent_to(user_param: str = "$1") -> str:
    return f"(cardinality(s.reviewer_ids) = 0 OR {user_param} = ANY(s.reviewer_ids))"


def reviewer_sees(user_param: str, scope_param: str) -> str:
    """Named reviewers, their managers, and super admins (plus dev admins outside production) retain access."""
    scoped = f"({scope_param}::text[] IS NULL OR (coalesce(s.brand_codes, '{{}}'::varchar[])::text[] || ARRAY[s.brand_code]::text[]) && {scope_param}::text[])"
    base = f"({scoped} AND ({sent_to(user_param)} OR {manager_access_sql(user_param)}))"
    return f"({base} OR {_super_or_dev_admin_sql(user_param)})"


async def has_admin_access(user_id, *, include_dev_admin: bool = False) -> bool:
    """Super admins always have full visibility; ADMIN role gets full visibility in non-production."""
    if include_dev_admin and not _is_dev():
        return False
    from postgresql_db.database import fetch_one

    codes = ("SUPER_ADMIN", "ADMIN") if include_dev_admin else ("SUPER_ADMIN",)
    row = await fetch_one(
        """
        SELECT (u.is_super_admin OR EXISTS (
            SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
            WHERE ur.user_id = u.id AND ur.is_active = true AND r.is_active = true
              AND r.deleted_at IS NULL AND r.code = ANY($2::text[])
        )) AS ok
        FROM users u WHERE u.id = $1 AND u.deleted_at IS NULL
        """,
        user_id, list(codes),
    )
    return bool(row and row["ok"])


async def is_dev_admin(user_id) -> bool:
    return await has_admin_access(user_id, include_dev_admin=True)
