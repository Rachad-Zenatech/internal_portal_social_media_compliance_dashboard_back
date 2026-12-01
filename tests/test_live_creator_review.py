import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException

from models.compliance.submission_model import SubmissionUpdate
from models.compliance.text_suggestion_model import TextEditSessionRequest, TextSuggestionDecision, TextSuggestionReply
from services.compliance.submissions import post_approval_suggestions, review_handoff_release
from services.compliance.submissions import submission_service as submissions
from services.compliance.submissions import text_edit_session as sessions
from services.compliance.submissions import text_suggestion_access as access
from services.compliance.submissions import text_suggestion_discussion as discussion
from services.compliance.submissions import text_suggestion_service as suggestions
from test_text_suggestions import SESSION_ID, environment, save_request


@asynccontextmanager
async def live_environment():
    async with environment() as values:
        row = values[0]
        row["approval_needed_by"] = datetime.now(timezone.utc) + timedelta(hours=1)
        with patch.object(suggestions, "may_edit_text", side_effect=access.may_suggest_text), \
                patch.object(sessions, "may_edit_text", side_effect=access.may_suggest_text), \
                patch.object(discussion, "may_edit_text", side_effect=access.may_suggest_text):
            yield values


def test_creator_reads_replies_and_applies_feedback_before_deadline_then_reviewer_continues():
    async def run():
        async with live_environment() as (row, conn, creator, reviewer, _):
            state = await suggestions.get_state(row["id"], reviewer)
            await suggestions.save_suggestions(row["id"], reviewer, save_request(
                revision=state.revision, text="New phrase. Second phrase.", html="<p>New phrase.</p><p>Second phrase.</p>"))
            state = await suggestions.get_state(row["id"], creator)
            assert state.can_suggest and state.can_resolve and state.can_reply
            item = state.suggestions[0]
            await discussion.add_reply(row["id"], item["id"], creator,
                                       TextSuggestionReply(client_id=uuid4(), text="Applying this correction now."))
            await suggestions.resolve_suggestion(row["id"], item["id"], creator,
                TextSuggestionDecision(revision=state.revision, decision="ACCEPTED"))
            assert row["status"] == "IN_REVIEW" and row["caption_text"].startswith("New phrase")
            state = await suggestions.get_state(row["id"], reviewer)
            assert state.text.startswith("New phrase") and state.can_suggest
            state = await sessions.change_session(row["id"], reviewer,
                TextEditSessionRequest(session_id=SESSION_ID, action="acquire"))
            await suggestions.save_suggestions(row["id"], reviewer, save_request(
                revision=state.revision, text="New phrase. Final phrase.", html="<p>New phrase.</p><p>Final phrase.</p>"))
            latest = await suggestions.get_state(row["id"], creator)
            assert latest.pending_count == 1 and len(latest.suggestions[0]["replies"]) == 1
            assert all("content_submission_files" not in sql for sql in conn.writes)
    asyncio.run(run())


def test_creator_can_propose_and_apply_own_text_with_existing_editor_lease():
    async def run():
        async with live_environment() as (row, _, creator, _, _):
            row["review_text_edit_session"] = None
            state = await sessions.change_session(row["id"], creator,
                TextEditSessionRequest(session_id=SESSION_ID, action="acquire"))
            state = await suggestions.save_suggestions(row["id"], creator, save_request(
                revision=state.revision, text="Creator phrase. Second phrase.", html="<p>Creator phrase.</p><p>Second phrase.</p>"))
            assert row["caption_text"].startswith("Old")
            item = state.suggestions[0]
            assert item["author_id"] == str(creator)
            await suggestions.resolve_suggestion(row["id"], item["id"], creator,
                TextSuggestionDecision(revision=state.revision, decision="ACCEPTED"))
            assert row["caption_text"].startswith("Creator phrase")
    asyncio.run(run())


def test_deadline_closes_proposals_and_reviewer_replies_but_keeps_feedback_readable():
    async def run():
        async with live_environment() as (row, _, creator, reviewer, _):
            state = await suggestions.get_state(row["id"], reviewer)
            state = await suggestions.save_suggestions(row["id"], reviewer, save_request(
                revision=state.revision, text="New phrase. Second phrase.", html="<p>New phrase.</p><p>Second phrase.</p>"))
            item = state.suggestions[0]
            row["approval_needed_by"] = datetime.now(timezone.utc) - timedelta(seconds=1)
            for actor in (creator, reviewer):
                state = await suggestions.get_state(row["id"], actor)
                assert not state.can_suggest and state.suggestions
                with pytest.raises(HTTPException) as error:
                    await sessions.change_session(row["id"], actor,
                        TextEditSessionRequest(session_id=SESSION_ID, action="acquire"))
                assert error.value.status_code == 403
            with pytest.raises(HTTPException) as error:
                await discussion.add_reply(row["id"], item["id"], reviewer,
                    TextSuggestionReply(client_id=uuid4(), text="Late feedback"))
            assert error.value.status_code == 403
            row["status"] = "CHANGES_REQUESTED"
            assert (await suggestions.get_state(row["id"], creator)).can_resolve
            assert not (await suggestions.get_state(row["id"], reviewer)).can_resolve
            submissions._require_editable(row)
    asyncio.run(run())


def test_live_workspace_is_creator_only_and_never_unlocks_generic_media_edits():
    async def run():
        creator, reviewer = uuid4(), uuid4()
        row = dict(id=uuid4(), created_by=creator, status="IN_REVIEW",
                   approval_needed_by=datetime.now(timezone.utc) + timedelta(hours=1))
        with patch.object(submissions, "_can_suggest", AsyncMock(return_value=False)):
            item = SimpleNamespace()
            await post_approval_suggestions.enrich([item], [row], creator)
            assert item.can_join_live_review and item.can_suggest_after_approval
            await post_approval_suggestions.enrich([item], [row], reviewer)
            assert not item.can_join_live_review and not item.can_suggest_after_approval
        with patch.object(submissions, "_get_owned_row", AsyncMock(return_value=row)):
            for data in (SubmissionUpdate(caption_text="Bypass"), SubmissionUpdate(ai_generated_images=True)):
                with pytest.raises(HTTPException) as error:
                    await submissions.update_submission(row["id"], creator, data)
                assert error.value.status_code == 409
            with pytest.raises(HTTPException) as error:
                await submissions.submit_for_review(row["id"], creator)
            assert error.value.status_code == 409
        assert not post_approval_suggestions.publishing_access(row).can_publish
    asyncio.run(run())


def test_remove_file_rechecks_media_lock_when_submission_races_into_review():
    async def run():
        post_id, creator = uuid4(), uuid4()
        conn = SimpleNamespace(fetchrow=AsyncMock(return_value={"status": "IN_REVIEW"}), fetchval=AsyncMock())

        class Context:
            async def __aenter__(self):
                return conn

            async def __aexit__(self, *args):
                pass

        conn.transaction = Context
        with patch.object(submissions, "_get_owned_row", AsyncMock(return_value={"status": "DRAFT", "script_required": False})), \
                patch.object(submissions, "get_pool", return_value=SimpleNamespace(acquire=Context)):
            with pytest.raises(HTTPException) as error:
                await submissions.remove_file(post_id, uuid4(), creator)
        assert error.value.status_code == 409
        conn.fetchval.assert_not_awaited()
    asyncio.run(run())


def test_handoff_ends_editor_leases_without_requiring_a_suggestion_decision():
    async def run():
        row = dict(id=uuid4(), created_by=uuid4(), current_version=2, reference_code="SUB-LIVE", title="Post")
        conn = SimpleNamespace(execute=AsyncMock(), fetchrow=AsyncMock(return_value=None))
        with patch.object(submissions, "_add_event", AsyncMock()):
            await review_handoff_release.release_one(conn, row, datetime.now(timezone.utc))
        update = conn.execute.call_args_list[0].args[0]
        assert "review_text_edit_session = NULL" in update and "publish_after_changes = true" in update
    asyncio.run(run())
