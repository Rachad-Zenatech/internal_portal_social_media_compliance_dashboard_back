"""Retain soft-deleted comment history without changing default visibility or write access."""
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from fastapi import HTTPException
from services.compliance.submissions import submission_service as service


def row(**changes):
    author = uuid4()
    return dict(id=uuid4(), submission_id=uuid4(), version_number=1, category="NOTE", body="Retained feedback",
        start_sec=None, end_sec=None, author_id=author, submission_created_by=author, resolved_at=None,
        created_at=datetime.now(timezone.utc), **changes)


class ClosedCommentHistoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_list_still_excludes_deleted_comments(self):
        with patch.object(service, "_get_owned_row", AsyncMock()), \
             patch.object(service, "fetch_all", AsyncMock(return_value=[])) as fetch, \
             patch.object(service, "_is_super_admin", AsyncMock(return_value=False)):
            await service.list_comments(uuid4(), uuid4())
        self.assertIn("AND c.deleted_at IS NULL", fetch.call_args.args[0])

    async def test_archived_list_retains_deleted_body_and_marks_it_read_only(self):
        item = row(deleted_at=datetime.now(timezone.utc))
        with patch.object(service, "_get_owned_row", AsyncMock()) as access, \
             patch.object(service, "fetch_all", AsyncMock(return_value=[item])) as fetch, \
             patch.object(service, "_is_super_admin", AsyncMock(return_value=True)):
            result = await service.list_comments(item["submission_id"], item["author_id"], include_deleted=True)
        access.assert_awaited_once_with(item["submission_id"], item["author_id"], manager_can_read=True)
        self.assertNotIn("AND c.deleted_at IS NULL", fetch.call_args.args[0])
        self.assertEqual(result[0].body, "Retained feedback")
        self.assertEqual(result[0].deleted_at, item["deleted_at"])
        self.assertFalse(result[0].can_delete)

    async def test_history_cannot_be_read_without_post_access(self):
        with patch.object(service, "_get_owned_row", AsyncMock(side_effect=HTTPException(status_code=403))), \
             patch.object(service, "fetch_all", AsyncMock()) as fetch:
            with self.assertRaises(HTTPException):
                await service.list_comments(uuid4(), uuid4(), include_deleted=True)
        fetch.assert_not_awaited()

    async def test_normal_comments_keep_existing_delete_permission(self):
        item = row()
        result = service._comment_out(item, item["author_id"], False)
        self.assertTrue(result.can_delete)
        self.assertIsNone(result.deleted_at)
