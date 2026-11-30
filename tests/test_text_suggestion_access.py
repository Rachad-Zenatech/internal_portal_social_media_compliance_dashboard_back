"""Proposed text edits follow feedback deadlines without granting direct editing."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch
from uuid import uuid4
from services.compliance.submissions.text_suggestion_access import may_suggest_text
from services.compliance.submissions import review_handoff, text_suggestion_discussion
from services.compliance.submissions import submission_service as subs


def test_suggesting_requires_open_feedback_window_and_never_grants_direct_edits():
    async def run():
        creator, reviewer = uuid4(), uuid4()
        row = dict(created_by=creator, status="IN_REVIEW", approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1))
        with patch.object(subs, "_can_suggest", AsyncMock(return_value=True)), patch.object(subs, "_is_super_admin", AsyncMock(return_value=False)):
            assert await may_suggest_text(row, reviewer)
            assert not await may_suggest_text(row, creator)
            assert not await review_handoff.may_edit_text(row, reviewer)
            row["approval_needed_by"] = datetime.now(timezone.utc)-timedelta(seconds=1)
            assert not await may_suggest_text(row, reviewer)
            row["status"] = "CHANGES_REQUESTED"
            assert not await may_suggest_text(row, reviewer)
            assert not await text_suggestion_discussion.may_reply(row, reviewer, None)
            assert await text_suggestion_discussion.may_reply(row, creator, None)
        row.update(status="IN_REVIEW", approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1))
        with patch.object(subs, "_can_suggest", AsyncMock(return_value=False)):
            assert not await may_suggest_text(row, reviewer)
    asyncio.run(run())


def test_super_admin_can_suggest_on_own_post_only_during_feedback_window():
    async def run():
        user = uuid4()
        row = dict(created_by=user, status="IN_REVIEW", approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1))
        with patch.object(subs, "_can_suggest", AsyncMock(return_value=True)), patch.object(subs, "_is_super_admin", AsyncMock(return_value=True)):
            assert await may_suggest_text(row, user)
            assert not await review_handoff.may_edit_text(row, user)
            row["approval_needed_by"] = datetime.now(timezone.utc)-timedelta(seconds=1)
            assert not await may_suggest_text(row, user)
            row.update(status="CHANGES_REQUESTED", approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1))
            assert not await may_suggest_text(row, user)
    asyncio.run(run())
