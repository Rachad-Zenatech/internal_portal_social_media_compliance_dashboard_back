"""Overlapping alternatives, scoped decisions and author withdrawal preserve original text."""
import asyncio
import copy
from uuid import uuid4

import pytest
from fastapi import HTTPException
from models.compliance.text_suggestion_model import TextSuggestionDecision
from services.compliance.submissions import text_suggestion_diff as rich
from services.compliance.submissions import text_suggestion_service as service
from test_text_suggestions import environment, lease, save_request


@pytest.mark.parametrize('left,right', [(3, 6), (3, 8), (5, 9), (4, 5), (5, 5)])
def test_acceptance_reanchors_overlapping_alternatives_without_losing_replies(left, right):
    original = '<p>abcdefghijk</p>'
    chosen = dict(id='a', start=4, end=7, before_html=original[4:7], after_html='ONE')
    other = dict(id='b', start=left, end=right, before_html=original[left:right], after_html='TWO',
                 status='PENDING', document_hash=rich.fingerprint(original), replies=[{'text': 'Keep this thread'}])
    expected = original[:left] + 'TWO' + original[right:]
    after = rich.apply_change(original, chosen, [chosen, other])
    assert after == original[:4] + 'ONE' + original[7:]
    assert other['document_hash'] == rich.fingerprint(after)
    assert other['replies'] == [{'text': 'Keep this thread'}]
    assert rich.apply_change(after, other, [other]) == expected


def test_identical_alternatives_resolve_together_and_stale_anchors_stay_stale():
    original = '<p>Old phrase</p>'
    chosen = dict(id='a', start=3, end=6, before_html='Old', after_html='New')
    duplicate = dict(chosen, id='b', status='PENDING', document_hash=rich.fingerprint(original))
    stale = dict(chosen, id='c', status='PENDING', document_hash='older-document')
    after = rich.apply_change(original, chosen, [chosen, duplicate, stale])
    assert duplicate['status'] == 'ACCEPTED' and duplicate['resolved_via'] == 'a'
    assert duplicate['document_hash'] == rich.fingerprint(after)
    assert stale['document_hash'] == 'older-document'


def test_different_reviewers_can_propose_same_passage_then_withdraw_own_only():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            state = await service.state_for(conn, row, reviewer)
            revision = state.revision
            first = await service.save_suggestions(row['id'], reviewer, save_request(
                revision=revision, text='New phrase. Second phrase.', html='<p>New phrase.</p><p>Second phrase.</p>'))
            first_id = first.suggestions[0]['id']
            row['review_text_suggestions'][0]['replies'] = [{'text': 'Discussion retained'}]
            second = uuid4()
            row['review_text_edit_session'] = lease(second)
            state = await service.save_suggestions(row['id'], second, save_request(
                revision=revision, text='Best phrase. Second phrase.', html='<p>Best phrase.</p><p>Second phrase.</p>'))
            assert state.revision == revision and len(state.suggestions) == 2
            assert row['caption_text'] == 'Old phrase. Second phrase.'
            with pytest.raises(HTTPException) as error:
                await service.resolve_suggestion(row['id'], first_id, second,
                    TextSuggestionDecision(revision=revision, decision='WITHDRAWN'))
            assert error.value.status_code == 403
            state = await service.resolve_suggestion(row['id'], first_id, reviewer,
                TextSuggestionDecision(revision=revision, decision='WITHDRAWN'))
            assert state.pending_count == 1 and state.revision == revision
            assert state.suggestions[0]['replies'] == [{'text': 'Discussion retained'}]
            assert row['latest_check'] == {'score': 100}
            assert row['caption_text'] == 'Old phrase. Second phrase.'
            with pytest.raises(HTTPException) as error:
                await service.resolve_suggestion(row['id'], first_id, reviewer,
                    TextSuggestionDecision(revision=revision, decision='WITHDRAWN'))
            assert error.value.status_code == 409
    asyncio.run(run())


def test_creator_can_choose_each_alternative_and_platform_threads_remain_visible():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            initial = await service.state_for(conn, row, reviewer)
            first = await service.save_suggestions(row['id'], reviewer, save_request(
                revision=initial.revision, text='New phrase. Second phrase.', html='<p>New phrase.</p><p>Second phrase.</p>'))
            second = uuid4()
            row['review_text_edit_session'] = lease(second)
            state = await service.save_suggestions(row['id'], second, save_request(
                revision=initial.revision, text='Best phrase. Second phrase.', html='<p>Best phrase.</p><p>Second phrase.</p>'))
            row['status'] = 'CHANGES_REQUESTED'
            state = await service.resolve_suggestion(row['id'], first.suggestions[0]['id'], creator,
                TextSuggestionDecision(revision=state.revision, decision='ACCEPTED'))
            alternative = next(item for item in state.suggestions if item['status'] == 'PENDING')
            assert alternative['applicable'] and alternative['before_text'] == 'New'
            state = await service.resolve_suggestion(row['id'], alternative['id'], creator,
                TextSuggestionDecision(revision=alternative['revision'], decision='ACCEPTED'))
            assert row['caption_text'] == rich.plain('<p>Best phrase.</p><p>Second phrase.</p>') and state.pending_count == 0
            scoped = copy.deepcopy(row['review_text_suggestions'][0])
            scoped.update(id=str(uuid4()), platform='FACEBOOK', status='PENDING')
            scoped['document_hash'] = rich.fingerprint(service.document_for(row, 'FACEBOOK')[1])
            row['review_text_suggestions'].append(scoped)
            state = await service.state_for(conn, row, creator)
            assert state.suggestions[-1]['platform'] == 'FACEBOOK' and state.suggestions[-1]['applicable']
            assert state.suggestions[-1]['revision'] != state.revision or state.html == service.document_for(row, 'FACEBOOK')[1]
    asyncio.run(run())
