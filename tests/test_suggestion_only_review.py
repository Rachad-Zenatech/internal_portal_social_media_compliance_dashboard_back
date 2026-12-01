import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from services.compliance.submissions import post_approval_suggestions as suggestions
from services.compliance.submissions import review_handoff, review_handoff_release
from services.compliance.submissions import submission_service as subs


class SuggestionOnlyReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.creator, self.reviewer = uuid4(), uuid4()
        self.row = dict(id=uuid4(), created_by=self.creator, status="IN_REVIEW", current_version=1,
                        approval_needed_by=datetime.now(timezone.utc) + timedelta(hours=1),
                        title="Post", reference_code="POST-1")

    async def test_deadline_applies_without_a_reviewer_decision(self):
        with patch.object(subs, "_can_suggest", AsyncMock(return_value=True)):
            await suggestions.require_comment(self.row, self.reviewer)
            self.row["approval_needed_by"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            with self.assertRaises(HTTPException) as error:
                await suggestions.require_comment(self.row, self.reviewer)
        self.assertEqual(error.exception.status_code, 403)

    async def test_due_date_fallback_and_creator_access_after_deadline(self):
        self.row.update(approval_needed_by=None, due_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        self.assertFalse(review_handoff.should_hold(self.row))
        await suggestions.require_comment(self.row, self.creator)

    async def test_creator_content_cannot_be_directly_edited_by_reviewers(self):
        self.assertFalse(await review_handoff.may_edit_text(self.row, self.reviewer))

    async def test_response_permissions_are_suggestion_only(self):
        item = SimpleNamespace(can_review=True, can_approve=True, can_delegate=True, can_manage_approval=True)
        with patch.object(subs, "_can_suggest", AsyncMock(return_value=True)):
            await suggestions.enrich([item], [self.row], self.reviewer)
        self.assertTrue(item.can_suggest_after_approval)
        for key in ("can_review", "can_approve", "can_delegate", "can_manage_approval", "review_decision_pending"):
            self.assertFalse(getattr(item, key))

    async def test_decision_endpoint_rejects_stale_clients(self):
        with patch.object(subs, "_get_owned_row", AsyncMock(return_value=self.row)):
            with self.assertRaises(HTTPException) as error:
                await subs.decide_review(self.row["id"], self.reviewer, None)
        self.assertEqual(error.exception.status_code, 403)

    async def test_suggesters_can_be_selected_without_an_approver(self):
        from models.compliance.review_routing_model import BrandReviewRouting, ManagerReviewGroup
        from models.compliance.submission_model import ReviewerOption
        from services.compliance.submissions import brand_review_routing

        row = {**self.row, "reviewer_ids": [self.reviewer], "brand_code": "BRAND"}
        manager = ReviewerOption(id=uuid4(), name="Manager", email="manager@example.test")
        suggester = ReviewerOption(id=self.reviewer, name="Suggester", email="reviewer@example.test", kind="SUGGESTER")
        options = BrandReviewRouting(groups=[ManagerReviewGroup(manager=manager, reviewers=[suggester])])
        with patch.object(brand_review_routing, "options", AsyncMock(return_value=options)):
            self.assertEqual(await subs._submit_reviewer_ids(row, False), [manager.id, self.reviewer])

    async def test_deadline_handoff_requires_neither_decision_nor_comments(self):
        conn = SimpleNamespace(execute=AsyncMock(), fetchrow=AsyncMock(return_value=None))
        with patch.object(subs, "_add_event", AsyncMock()) as event:
            await review_handoff_release.release_one(conn, self.row, datetime.now(timezone.utc))
        update = conn.execute.call_args_list[0].args[0]
        self.assertIn("publish_after_changes = true", update)
        self.assertIn("due_at = NULL", update)
        self.assertEqual(event.call_args.args[4], self.creator)
        self.assertTrue(event.call_args.args[5]["suggestion_only"])

    async def test_release_selects_expired_windows_without_joining_decisions(self):
        conn = SimpleNamespace(fetch=AsyncMock(return_value=[]))

        class Context:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                pass

        conn.transaction = Context
        with patch.object(review_handoff_release, "get_pool", return_value=SimpleNamespace(acquire=Context)):
            self.assertEqual(await review_handoff_release.release_due(), 0)
        query = conn.fetch.call_args.args[0]
        self.assertIn("coalesce(s.approval_needed_by, s.due_at) <= NOW()", query)
        self.assertIn("SKIP LOCKED", query)
        self.assertNotIn("content_review_jobs", query)

    async def test_reviewers_cannot_reassign_creator_content(self):
        from services.compliance.submissions import delegation_service
        with patch.object(subs, "_get_owned_row", AsyncMock(return_value=self.row)):
            with self.assertRaises(HTTPException) as error:
                await delegation_service.delegate(self.row["id"], self.reviewer, None)
        self.assertEqual(error.exception.status_code, 403)

    def test_feedback_email_does_not_claim_approval_or_required_changes(self):
        from services.notifications.review_email.policy import outcome_label
        label = outcome_label(dict(event_kind="REVIEW_HANDOFF_RELEASED", details={"suggestion_only": True}))
        self.assertIn("optional", label)
        self.assertNotIn("approved", label)
