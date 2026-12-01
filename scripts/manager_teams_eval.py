"""Manager team policy and isolated PostgreSQL regressions using temporary tables only.

Run with MANAGER_TEAM_DB_TESTS=1 to include database checks against the configured
local database. Every fixture table is temporary and its transaction is rolled back.
"""
from contextlib import asynccontextmanager
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import HTTPException
from models.shared.manager_team_model import MoveReviewer
from services.shared.auth import manager_team_policy as policy, manager_team_service as service


class PolicyTests(unittest.TestCase):
    def profile(self, **updates):
        row = dict(is_admin=False, is_manager=False, is_reviewer=False,
                   manager_valid=False, direct_brands=[], manager_brands=[])
        return {**row, **updates}

    def test_creators_keep_independent_brand_access(self):
        self.assertIsNone(policy.scope_of(self.profile()))
        self.assertEqual(policy.scope_of(self.profile(direct_brands=['A'], manager_brands=['B'])), ['A'])

    def test_reviewers_ignore_legacy_direct_grants_and_inherit_their_manager(self):
        self.assertEqual(policy.scope_of(self.profile(is_reviewer=True, direct_brands=['B'])), [])
        self.assertEqual(policy.scope_of(self.profile(is_reviewer=True, manager_valid=True,
                                                     direct_brands=['B'], manager_brands=['A'])), ['A'])

    def test_empty_manager_brands_do_not_mean_all_brands(self):
        self.assertEqual(policy.scope_of(self.profile(is_manager=True)), [])
        self.assertIsNone(policy.scope_of(self.profile(is_admin=True, is_manager=True)))


class SingleConnection:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


@unittest.skipUnless(os.getenv('MANAGER_TEAM_DB_TESTS') == '1', 'Set MANAGER_TEAM_DB_TESTS=1 for temporary-table database checks')
class DatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from postgresql_db.database import create_pool, get_pool
        await create_pool()
        self.acquired = get_pool().acquire()
        self.conn = await self.acquired.__aenter__()
        self.tx = self.conn.transaction()
        await self.tx.start()
        await self.conn.execute('''
            CREATE TEMP TABLE users(id uuid PRIMARY KEY, full_name text, email text, review_manager_id uuid,
                is_active boolean DEFAULT true, deleted_at timestamptz, is_super_admin boolean DEFAULT false,
                updated_at timestamptz, updated_by uuid);
            CREATE TEMP TABLE roles(id uuid PRIMARY KEY, code text, is_active boolean DEFAULT true, deleted_at timestamptz);
            CREATE TEMP TABLE user_roles(user_id uuid, role_id uuid, is_active boolean DEFAULT true);
            CREATE TEMP TABLE brands(code text, name text, is_active boolean DEFAULT true, sort_order int DEFAULT 0);
            CREATE TEMP TABLE user_brands(user_id uuid, brand_code text);
            CREATE TEMP TABLE permission_groups(id int, code text);
            CREATE TEMP TABLE role_permission_groups(role_id uuid, permission_group_id int);
            CREATE TEMP TABLE audit_logs(actor_user_id uuid, action text, entity_type text, entity_id uuid,
                old_value text, new_value text, ip_address text, user_agent text, created_at timestamptz);
        ''')
        self.admin, self.m1, self.m2, self.reviewer, self.creator, self.unassigned = [uuid4() for _ in range(6)]
        manager_role, reviewer_role, creator_role = [uuid4() for _ in range(3)]
        await self.conn.executemany('INSERT INTO roles(id,code) VALUES($1,$2)', [
            (manager_role, 'MANAGER'), (reviewer_role, 'REVIEWER'), (creator_role, 'CREATOR')])
        await self.conn.execute("INSERT INTO permission_groups VALUES(1,'CONTENT_REVIEW_PUBLISH')")
        await self.conn.executemany('INSERT INTO role_permission_groups VALUES($1,1)', [(manager_role,), (reviewer_role,)])
        for person, name, role in [(self.m1, 'Manager A', manager_role), (self.m2, 'Manager B', manager_role),
                                   (self.reviewer, 'Reviewer', reviewer_role), (self.creator, 'Creator', creator_role),
                                   (self.unassigned, 'Unassigned', reviewer_role)]:
            await self.conn.execute('INSERT INTO users(id,full_name,email) VALUES($1,$2,$3)', person, name, name + '@example.test')
            await self.conn.execute('INSERT INTO user_roles(user_id,role_id) VALUES($1,$2)', person, role)
        await self.conn.execute("INSERT INTO users(id,email,is_super_admin) VALUES($1,'admin@example.test',true)", self.admin)
        await self.conn.execute('UPDATE users SET review_manager_id=$2 WHERE id=$1', self.reviewer, self.m1)
        await self.conn.execute("INSERT INTO brands(code,name) VALUES('A','Brand A'),('B','Brand B')")
        await self.conn.executemany('INSERT INTO user_brands VALUES($1,$2)', [
            (self.m1, 'A'), (self.m2, 'B'), (self.reviewer, 'B'), (self.creator, 'B'), (self.unassigned, 'A')])
        self.cache = AsyncMock()
        self.patches = [patch.object(service, 'get_pool', return_value=SingleConnection(self.conn)),
                        patch.object(service, 'fetch_one', self.conn.fetchrow), patch.object(service, 'fetch_all', self.conn.fetch),
                        patch('services.shared.auth.rbac_audit.publish_audit_log_from_conn', new_callable=AsyncMock),
                        patch.object(service, 'emit_cache_invalidation', self.cache)]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        from postgresql_db.database import close_pool
        for item in reversed(self.patches):
            item.stop()
        await self.tx.rollback()
        await self.acquired.__aexit__(None, None, None)
        await close_pool()

    async def test_explicit_teams_and_live_brand_inheritance(self):
        teams = await service.teams(self.admin)
        self.assertEqual({person.id for person in teams.managers}, {self.m1, self.m2})
        self.assertEqual({person.id for person in teams.reviewers}, {self.reviewer, self.unassigned})
        self.assertEqual(await service.get_scope(self.reviewer), ['A'])
        self.assertEqual(await service.get_scope(self.creator), ['B'])
        self.assertEqual(await service.get_scope(self.unassigned), [])
        await self.conn.execute("UPDATE user_brands SET brand_code='B' WHERE user_id=$1", self.m1)
        self.assertEqual(await service.get_scope(self.reviewer), ['B'])

    async def test_move_unassign_audit_and_stale_assignment_protection(self):
        request = MoveReviewer(manager_id=self.m2, expected_manager_id=self.m1)
        await service.move_reviewer(self.reviewer, request, self.admin)
        self.assertEqual(await service.get_scope(self.reviewer), ['B'])
        self.assertEqual(await self.conn.fetchval("SELECT count(*) FROM audit_logs WHERE entity_type='reviewer_team'"), 1)
        self.cache.assert_awaited_once_with(scope='permissions')
        with self.assertRaises(HTTPException) as stale:
            await service.move_reviewer(self.reviewer, request, self.admin)
        self.assertEqual(stale.exception.status_code, 409)
        await service.move_reviewer(self.reviewer, MoveReviewer(manager_id=None, expected_manager_id=self.m2), self.admin)
        self.assertEqual(await service.get_scope(self.reviewer), [])

    async def test_admin_only_and_invalid_memberships_are_rejected(self):
        for actor, person, manager, expected, status in [
            (self.m1, self.reviewer, self.m2, self.m1, 403),
            (self.admin, self.creator, self.m1, None, 422),
            (self.admin, self.m1, self.m2, None, 422),
            (self.admin, self.reviewer, self.creator, self.m1, 422),
            (self.admin, self.reviewer, self.reviewer, self.m1, 422),
        ]:
            with self.assertRaises(HTTPException) as error:
                await service.move_reviewer(person, MoveReviewer(manager_id=manager, expected_manager_id=expected), actor)
            self.assertEqual(error.exception.status_code, status)
        with self.assertRaises(HTTPException):
            await service.require_brand_edit(self.conn, self.reviewer, self.admin)
        with self.assertRaises(HTTPException):
            await service.require_brand_edit(self.conn, self.m1, self.m2)

    async def test_team_move_removes_old_named_content_access(self):
        from services.compliance.submissions.review_hierarchy_service import managed_reviewers_sql, reviewer_sees
        self.assertIn(self.reviewer, await self.conn.fetchval('SELECT ' + managed_reviewers_sql('$1'), self.m1))
        await service.move_reviewer(self.reviewer, MoveReviewer(manager_id=self.m2, expected_manager_id=self.m1), self.admin)
        self.assertNotIn(self.reviewer, await self.conn.fetchval('SELECT ' + managed_reviewers_sql('$1'), self.m1))
        sql = "SELECT count(*) FROM (SELECT ARRAY['A']::varchar[] AS brand_codes,'A'::varchar AS brand_code,ARRAY[$1::uuid] AS reviewer_ids) s WHERE " + reviewer_sees('$1', '$2')
        self.assertEqual(await self.conn.fetchval(sql, self.reviewer, ['B']), 0)
        await self.conn.execute('UPDATE users SET is_active=false WHERE id=$1', self.m2)
        self.assertEqual(await service.get_scope(self.reviewer), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
