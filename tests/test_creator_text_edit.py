"""Direct creator edits share reviewed text without creating a proposal."""
import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from fastapi import HTTPException

from services.compliance.submissions import creator_text_edit as edits
from services.compliance.submissions import text_suggestion_service as suggestions
from test_live_creator_review import live_environment
from test_text_suggestions import lease, save_request


def test_creator_save_is_immediately_readable_and_preserves_unaffected_feedback():
    async def run():
        async with live_environment() as (row, conn, creator, reviewer, subs):
            with patch.object(edits, "get_pool", suggestions.get_pool):
                initial = await suggestions.get_state(row["id"], reviewer)
                await suggestions.save_suggestions(row["id"], reviewer, save_request(
                    revision=initial.revision, text="Old phrase. Final phrase.",
                    html="<p>Old phrase.</p><p>Final phrase.</p>"))
                row["review_text_edit_session"] = lease(creator)
                state = await suggestions.get_state(row["id"], creator)
                assert state.can_edit_text
                await edits.save_text(row["id"], creator, save_request(
                    revision=state.revision, text="Creator phrase. Second phrase.",
                    html="<p>Creator phrase.</p><p>Second phrase.</p>"))
                latest = await suggestions.get_state(row["id"], reviewer)
                assert " ".join(latest.text.split()) == "Creator phrase. Second phrase."
                assert not latest.can_edit_text and latest.can_suggest
                assert latest.pending_count == 1 and latest.suggestions[0]["applicable"]
                assert latest.suggestions[0]["author_id"] == str(reviewer)
                assert row["status"] == "IN_REVIEW" and row["latest_check"] is None
                assert row["review_text_edit_session"] is None
                assert not any("content_submission_files" in sql for sql in conn.writes)
                assert subs._add_event.call_args.args[2] == "CREATOR_TEXT_EDITED"
    asyncio.run(run())


def test_overlapping_feedback_stays_attributed_and_cannot_overwrite_creator_save():
    async def run():
        async with live_environment() as (row, _, creator, reviewer, _):
            with patch.object(edits, "get_pool", suggestions.get_pool):
                state = await suggestions.get_state(row["id"], reviewer)
                await suggestions.save_suggestions(row["id"], reviewer, save_request(
                    revision=state.revision, text="Reviewer phrase. Second phrase.",
                    html="<p>Reviewer phrase.</p><p>Second phrase.</p>"))
                row["review_text_edit_session"] = lease(creator)
                state = await suggestions.get_state(row["id"], creator)
                latest = await edits.save_text(row["id"], creator, save_request(
                    revision=state.revision, text="Creator phrase. Second phrase.",
                    html="<p>Creator phrase.</p><p>Second phrase.</p>"))
                item = latest.suggestions[0]
                assert item["status"] == "PENDING" and not item["applicable"]
                assert item["author_id"] == str(reviewer) and item["resolution_note"]
    asyncio.run(run())


@pytest.mark.parametrize("failure,expected", [("reviewer", 403), ("deadline", 403), ("stale", 409), ("lease", 423), ("empty", 422)])
def test_direct_save_enforces_creator_deadline_revision_and_lease(failure, expected):
    async def run():
        async with live_environment() as (row, _, creator, reviewer, _):
            with patch.object(edits, "get_pool", suggestions.get_pool):
                row["review_text_edit_session"] = lease(creator)
                state = await suggestions.get_state(row["id"], creator)
                if failure == "deadline":
                    row["approval_needed_by"] = datetime.now(timezone.utc) - timedelta(seconds=1)
                if failure == "lease":
                    row["review_text_edit_session"] = lease(reviewer)
                request = save_request(revision="old" if failure == "stale" else state.revision,
                                       text=" " if failure == "empty" else "Updated", html="<p> </p>" if failure == "empty" else "<p>Updated</p>")
                with pytest.raises(HTTPException) as error:
                    await edits.save_text(row["id"], reviewer if failure == "reviewer" else creator, request)
                assert error.value.status_code == expected
                assert row["caption_text"] == "Old phrase. Second phrase."
    asyncio.run(run())
