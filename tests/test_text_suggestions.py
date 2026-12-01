"""Suggestions retain originals, resolve independently, preserve markup and enforce actor/round access."""
import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from fastapi import HTTPException
from models.compliance.text_suggestion_model import TextSuggestionSave, TextSuggestionDecision
from services.compliance.submissions import text_suggestion_diff as rich
from services.compliance.submissions import text_suggestion_service as service

SESSION_ID = uuid4()


def lease(user_id, session_id=SESSION_ID):
    return dict(owner_id=str(user_id), owner_name='Test Reviewer', session_id=str(session_id),
                expires_at=(datetime.now(timezone.utc) + timedelta(seconds=90)).isoformat())


def save_request(**fields):
    return TextSuggestionSave(edit_session=SESSION_ID, **fields)


def test_independent_changes_rebase_in_both_orders_with_emoji_and_links():
    original = '<p>🚁 Old <strong><a href="https://example.com">report</a></strong> is ready.</p><p>Next paragraph.</p>'
    proposed = original.replace('Old', 'New').replace('Next', 'Final')
    changes = [dict(change, id=str(index)) for index, change in enumerate(rich.diff(original, proposed))]
    assert len(changes) == 2
    for order in (changes, list(reversed(changes))):
        pending = copy.deepcopy(changes)
        result = original
        for change in order:
            active = next(s for s in pending if s['id'] == change['id'])
            result = rich.apply_change(result, active, pending)
            pending.remove(active)
        assert result == proposed
        assert '<strong><a href="https://example.com">report</a></strong>' in result


def test_formatting_is_atomic_and_unsafe_markup_is_removed():
    before = '<p>Keep <strong>this</strong> link.</p>'
    after = '<p>Keep <em>this</em> link.</p>'
    changes = rich.diff(before, after)
    assert len(changes) == 1 and changes[0]['formatting']
    assert rich.apply_change(before, dict(changes[0], id='format'), []) == after
    assert rich.canonical('Safe', '<p onclick="alert(1)">Safe<script>alert(1)</script></p>') == '<p>Safe</p>'
    before = '<p>Keep <strong>this</strong> link.</p><p>Old paragraph.</p>'
    after = '<p>Keep <em>this</em> link.</p><p>New paragraph.</p>'
    changes = rich.diff(before, after)
    assert len(changes) == 2 and changes[0]['formatting'] and not changes[1]['formatting']


def test_overlapping_suggestions_and_empty_acceptance_are_not_allowed():
    assert rich.overlaps({'start': 2, 'end': 2}, {'start': 2, 'end': 4})
    assert not rich.overlaps({'start': 0, 'end': 2}, {'start': 4, 'end': 5})
    with pytest.raises(HTTPException) as error:
        rich.apply_change('<p>Only text</p>', dict(start=0, end=16, before_html='<p>Only text</p>', after_html='', id='x'), [])
    assert error.value.status_code == 422


class Connection:
    def __init__(self, row):
        self.row = row
        self.writes = []

    @asynccontextmanager
    async def transaction(self):
        yield

    async def fetchrow(self, sql, *args):
        return copy.deepcopy(self.row)

    async def fetchval(self, sql, *args):
        return 'Test Reviewer'

    async def execute(self, sql, *args):
        self.writes.append(sql)
        if 'review_text_suggestions=$2' in sql:
            self.row['review_text_suggestions'] = json.loads(args[1])
        elif 'review_text_edit_session=$2' in sql:
            self.row['review_text_edit_session'] = json.loads(args[1]) if args[1] else None
        elif 'review_text_edit_session=NULL' in sql:
            self.row['review_text_edit_session'] = None
        elif 'SET caption_text=$2' in sql:
            self.row.update(caption_text=args[1], caption_html=args[2], latest_check=None)


class Pool:
    def __init__(self, conn):
        self.conn = conn
        self.lock = asyncio.Lock()

    @asynccontextmanager
    async def acquire(self):
        async with self.lock:
            yield self.conn


@asynccontextmanager
async def environment():
    from services.compliance import submissions as package
    creator, reviewer = uuid4(), uuid4()
    row = dict(id=uuid4(), current_version=1, created_by=creator, reviewer_ids=[reviewer], brand_code='ZENATECH',
               status='IN_REVIEW', approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1), caption_text='Old phrase. Second phrase.', caption_html='<p>Old phrase.</p><p>Second phrase.</p>',
               platforms=['FACEBOOK'], platform_captions={}, review_text_suggestions=[], latest_check={'score': 100},
               review_text_edit_session=lease(reviewer))
    conn = Connection(row)
    subs = SimpleNamespace(_get_owned_row=AsyncMock(side_effect=lambda *a, **k: copy.deepcopy(row)),
                           _platform_captions=lambda value: value.get('platform_captions') or {}, _add_event=AsyncMock(),
                           _can_suggest=AsyncMock(return_value=True))
    async def allowed(value, user_id, connection=None):
        return value['status'] == 'IN_REVIEW' and user_id != creator
    from services.compliance.submissions import text_edit_session, text_suggestion_discussion
    pool = Pool(conn)
    with patch.object(package, 'submission_service', subs, create=True), patch.object(service, 'get_pool', return_value=pool), patch.object(service, 'may_edit_text', side_effect=allowed), patch.object(text_edit_session, 'get_pool', return_value=pool), patch.object(text_edit_session, 'may_edit_text', side_effect=allowed), patch.object(text_suggestion_discussion, 'get_pool', return_value=pool), patch.object(text_suggestion_discussion, 'may_edit_text', side_effect=allowed):
        yield row, conn, creator, reviewer, subs


def test_saved_suggestions_do_not_change_original_and_creator_decides_each_one():
    async def run():
        async with environment() as (row, conn, creator, reviewer, subs):
            initial = await service.state_for(conn, row, reviewer)
            proposed = '<p>New phrase.</p><p>Final phrase.</p>'
            state = await service.save_suggestions(row['id'], reviewer, save_request(
                revision=initial.revision, text='New phrase. Final phrase.', html=proposed))
            assert state.pending_count == 2
            assert row['caption_text'] == 'Old phrase. Second phrase.' and row['latest_check'] == {'score': 100}
            assert not any('content_edited_at' in sql for sql in conn.writes)
            row['status'] = 'CHANGES_REQUESTED'
            state = await service.state_for(conn, row, creator)
            state = await service.resolve_suggestion(row['id'], state.suggestions[0]['id'], creator,
                TextSuggestionDecision(revision=state.revision, decision='ACCEPTED'))
            assert row['caption_html'] == '<p>New phrase.</p><p>Second phrase.</p>'
            assert row['latest_check'] is None
            unchanged = row['caption_html']
            state = await service.resolve_suggestion(row['id'], state.suggestions[1]['id'], creator,
                TextSuggestionDecision(revision=state.revision, decision='REJECTED'))
            assert state.pending_count == 0 and row['caption_html'] == unchanged
            assert [s['status'] for s in state.suggestions] == ['ACCEPTED', 'REJECTED']
            assert subs._add_event.await_count == 4
    asyncio.run(run())


def test_resolution_permissions_stale_edits_and_duplicate_decisions():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            initial = await service.state_for(conn, row, reviewer)
            state = await service.save_suggestions(row['id'], reviewer, save_request(
                revision=initial.revision, text='New phrase. Second phrase.', html='<p>New phrase.</p><p>Second phrase.</p>'))
            item = state.suggestions[0]
            for actor, expected in ((reviewer, 403),):
                with pytest.raises(HTTPException) as error:
                    await service.resolve_suggestion(row['id'], item['id'], actor, TextSuggestionDecision(revision=state.revision, decision='ACCEPTED'))
                assert error.value.status_code == expected
            row['status'] = 'CHANGES_REQUESTED'
            state = await service.state_for(conn, row, creator)
            with pytest.raises(HTTPException) as error:
                await service.resolve_suggestion(row['id'], item['id'], creator, TextSuggestionDecision(revision='old', decision='ACCEPTED'))
            assert error.value.status_code == 409
            row['caption_html'] = '<p>Externally edited.</p>'
            state = await service.state_for(conn, row, creator)
            with pytest.raises(HTTPException) as error:
                await service.resolve_suggestion(row['id'], item['id'], creator, TextSuggestionDecision(revision=state.revision, decision='ACCEPTED'))
            assert error.value.status_code == 409
            state = await service.resolve_suggestion(row['id'], item['id'], creator, TextSuggestionDecision(revision=state.revision, decision='REJECTED'))
            assert state.pending_count == 0
            with pytest.raises(HTTPException):
                await service.resolve_suggestion(row['id'], item['id'], creator, TextSuggestionDecision(revision=state.revision, decision='REJECTED'))
    asyncio.run(run())


def test_pending_suggestions_remain_optional_in_feedback_workflow():
    from datetime import datetime, timezone
    from services.compliance.submissions.approved_revision import approval_outcome
    row = dict(current_version=2, publish_at=None, review_text_suggestions=[
        dict(id='one', status='PENDING', version=2)])
    request = SimpleNamespace(publish_after_changes=False, publish_at=None, publish_now=False)
    _, status, _ = approval_outcome(row, request, datetime.now(timezone.utc))
    assert status == 'APPROVED' and not request.publish_after_changes
    assert service.pending_for(row)[0]['id'] == 'one'


def test_editing_own_suggestion_updates_its_existing_thread():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            initial = await service.state_for(conn, row, reviewer)
            data = save_request(revision=initial.revision, text='New phrase. Second phrase.',
                                      html='<p>New phrase.</p><p>Second phrase.</p>')
            state = await service.save_suggestions(row['id'], reviewer, data)
            data.revision = state.revision
            row["review_text_edit_session"] = lease(reviewer)
            original_id = state.suggestions[0]['id']
            state = await service.save_suggestions(row['id'], reviewer, data)
            assert state.suggestions[0]['id'] == original_id
            assert len(row['review_text_suggestions']) == 1
            row['status'] = 'IN_REVIEW'
            visible = await service.state_for(conn, row, creator)
            assert visible.can_resolve and visible.suggestions[0]["id"] == original_id
            row['current_version'] = 2
            assert service.pending_for(row) == []
    asyncio.run(run())
