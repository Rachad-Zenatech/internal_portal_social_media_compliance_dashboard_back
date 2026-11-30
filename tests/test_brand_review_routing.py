import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException

from models.compliance.review_routing_model import BrandReviewRouting, ManagerReviewGroup
from models.compliance.submission_model import ReviewerOption
from services.compliance.submissions import brand_review_routing as routing
from services.compliance.submissions import submission_service as subs


class BrandReviewRoutingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.creator, self.outsider = uuid4(), uuid4()
        self.manager = ReviewerOption(id=uuid4(), name="Brand manager", email="manager@example.test")
        self.reviewer = ReviewerOption(id=uuid4(), name="Team reviewer", email="reviewer@example.test")
        self.group = ManagerReviewGroup(manager=self.manager, reviewers=[self.reviewer])
        self.routing = BrandReviewRouting(groups=[self.group])

    def test_manager_is_added_without_requiring_a_manual_pick(self):
        self.assertEqual(routing.recipient_ids(self.routing, []), [self.manager.id])

    def test_manager_cannot_be_omitted_and_duplicate_picks_are_removed(self):
        selected = [self.reviewer.id, self.reviewer.id, self.manager.id]
        self.assertEqual(routing.recipient_ids(self.routing, selected), [self.manager.id, self.reviewer.id])

    def test_reviewer_outside_managers_team_is_rejected(self):
        with self.assertRaises(HTTPException) as error:
            routing.recipient_ids(self.routing, [self.outsider])
        self.assertEqual(error.exception.status_code, 422)

    def test_brand_without_manager_requires_configuration(self):
        with self.assertRaises(HTTPException) as error:
            routing.recipient_ids(BrandReviewRouting(), [])
        self.assertIn("Content Manager", error.exception.detail["message"])

    def test_all_assigned_managers_are_included(self):
        other = self.manager.model_copy(update={"id": uuid4()})
        groups = BrandReviewRouting(groups=[self.group, ManagerReviewGroup(manager=other)])
        self.assertEqual(routing.recipient_ids(groups, []), [self.manager.id, other.id])

    async def test_no_brand_returns_no_managers(self):
        with patch.object(routing, "fetch_all", AsyncMock()) as read:
            self.assertEqual(await routing.manager_rows([]), [])
        read.assert_not_awaited()

    async def test_options_only_include_reviewers_below_manager(self):
        manager_row = dict(id=self.manager.id, full_name=self.manager.name, email=self.manager.email,
                           is_super_admin=False, reviewer_ids=[self.reviewer.id])
        outsider = self.reviewer.model_copy(update={"id": self.outsider})
        with patch.object(routing, "manager_rows", AsyncMock(return_value=[manager_row])), \
                patch.object(subs, "reviewer_options", AsyncMock(return_value=[self.manager, self.reviewer, outsider])):
            result = await routing.options(self.creator, ["ZENATECH"])
        self.assertEqual(result.groups[0].manager.id, self.manager.id)
        self.assertEqual([person.id for person in result.groups[0].reviewers], [self.reviewer.id])

    async def test_manager_remains_automatic_when_creating_their_own_post(self):
        manager_row = dict(id=self.manager.id, full_name=self.manager.name, email=self.manager.email,
                           is_super_admin=False, reviewer_ids=[self.reviewer.id])
        with patch.object(routing, "manager_rows", AsyncMock(return_value=[manager_row])), \
                patch.object(subs, "reviewer_options", AsyncMock(return_value=[self.reviewer])):
            result = await routing.options(self.manager.id, ["ZENATECH"])
        self.assertEqual(routing.recipient_ids(result, []), [self.manager.id])

    async def test_submission_enforces_routing_independently_of_client(self):
        row = dict(created_by=self.creator, brand_code="ZENATECH", reviewer_ids=[self.reviewer.id])
        with patch.object(routing, "options", AsyncMock(return_value=self.routing)):
            self.assertEqual(await subs._submit_reviewer_ids(row, False), [self.manager.id, self.reviewer.id])
            row["reviewer_ids"] = [self.outsider]
            with self.assertRaises(HTTPException):
                await subs._submit_reviewer_ids(row, False)

    async def test_final_publication_keeps_existing_review_assignments(self):
        row = dict(reviewer_ids=[self.reviewer.id])
        with patch.object(routing, "options", AsyncMock()) as load:
            self.assertEqual(await subs._submit_reviewer_ids(row, True), [self.reviewer.id])
        load.assert_not_awaited()

    async def test_feedback_notifications_follow_selected_recipients(self):
        row = dict(id=uuid4(), reference_code="SUB-TEST", title="Post")
        recipients = [self.manager.id, self.reviewer.id]
        with patch.object(subs, "fetch_one", AsyncMock(return_value={"full_name": "Creator"})), \
                patch.object(subs, "_review_recipients", AsyncMock(return_value=recipients)), \
                patch.object(subs, "_notify", AsyncMock()) as notify, \
                patch.object(subs.approval_path_service, "load_rules", AsyncMock()) as old_approvers:
            await subs._notify_reviewers(row, 1, "Score 100", self.creator)
        self.assertEqual(notify.call_args.args[0], recipients)
        self.assertIn("feedback", notify.call_args.args[1])
        old_approvers.assert_not_awaited()
