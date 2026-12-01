"""Shared effective brand policy for managers, reviewers and independent creators."""


def role_sql(alias, code):
    return f"""EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
        WHERE ur.user_id = {alias}.id AND ur.is_active AND r.is_active AND r.deleted_at IS NULL
          AND r.code = '{code}')"""


def reviewer_sql(alias):
    return f"""EXISTS (SELECT 1 FROM user_roles ur JOIN roles r ON r.id = ur.role_id
        JOIN role_permission_groups rpg ON rpg.role_id = r.id
        JOIN permission_groups g ON g.id = rpg.permission_group_id
        WHERE ur.user_id = {alias}.id AND ur.is_active AND r.is_active AND r.deleted_at IS NULL
          AND g.code IN ('CONTENT_REVIEW_PUBLISH', 'CONTENT_REVIEW_SUGGEST'))"""


def manager_valid_sql(alias):
    return f"""EXISTS (SELECT 1 FROM users manager WHERE manager.id = {alias}.review_manager_id
        AND manager.is_active AND manager.deleted_at IS NULL AND {role_sql('manager', 'MANAGER')})"""


def brands_sql(alias, *, inherited=False):
    owner = f"{alias}.review_manager_id" if inherited else f"{alias}.id"
    valid = f"AND {manager_valid_sql(alias)}" if inherited else ""
    return f"""ARRAY(SELECT ub.brand_code::text FROM user_brands ub JOIN brands b ON b.code = ub.brand_code
        WHERE ub.user_id = {owner} AND b.is_active {valid} ORDER BY ub.brand_code)"""


def effective_brands_sql(alias):
    return f"""(CASE WHEN {role_sql(alias, 'MANAGER')} THEN {brands_sql(alias)}
        WHEN {reviewer_sql(alias)} THEN {brands_sql(alias, inherited=True)} ELSE {brands_sql(alias)} END)"""


def profile_query(where="u.id = $1"):
    return f"""SELECT u.id, u.full_name, u.email, u.review_manager_id,
        (u.is_super_admin OR {role_sql('u', 'SUPER_ADMIN')}) AS is_admin,
        {role_sql('u', 'MANAGER')} AS is_manager, {reviewer_sql('u')} AS is_reviewer,
        {manager_valid_sql('u')} AS manager_valid,
        (SELECT coalesce(m.full_name, m.email) FROM users m WHERE m.id = u.review_manager_id) AS manager_name,
        {brands_sql('u')} AS direct_brands, {brands_sql('u', inherited=True)} AS manager_brands
        FROM users u WHERE u.is_active AND u.deleted_at IS NULL AND ({where})"""


def kind_of(row):
    if row['is_admin']:
        return 'ADMIN'
    if row['is_manager']:
        return 'MANAGER'
    return 'REVIEWER' if row['is_reviewer'] else 'CREATOR'


def scope_of(row):
    kind = kind_of(row)
    if kind == 'ADMIN':
        return None
    if kind == 'REVIEWER':
        return list(row['manager_brands']) if row['manager_valid'] else []
    direct = list(row['direct_brands'])
    return None if kind == 'CREATOR' and not direct else direct
