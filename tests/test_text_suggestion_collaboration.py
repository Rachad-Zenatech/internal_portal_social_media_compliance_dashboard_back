"""Editing leases, operation grouping and concurrent suggestion replies."""
import asyncio
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from fastapi import HTTPException
from models.compliance.text_suggestion_model import TextEditSessionRequest, TextSuggestionReply, SuggestionGroup
from services.compliance.submissions import text_edit_session as sessions
from services.compliance.submissions import text_suggestion_discussion as discussion
from services.compliance.submissions import text_suggestion_service as service
from services.compliance.submissions.text_suggestion_groups import grouped_changes
from test_text_suggestions import environment, save_request, SESSION_ID


def test_previously_saved_word_fragments_group_without_losing_ids_or_replies():
    from services.compliance.submissions import text_suggestion_diff as rich
    from services.compliance.submissions.text_suggestion_legacy_groups import matches
    document = '<p>in July 2026</p>'
    row = dict(current_version=1, caption_text='in July 2026', caption_html=document, platforms=[])
    items = [dict(id=str(index), status='PENDING', version=1, platform=None, author_id='reviewer', created_at='same-save',
                  document_hash=rich.fingerprint(document), start=start, end=end, before_html=old, after_html=new,
                  before_text=old, after_text=new, replies=[]) for index, (start, end, old, new) in enumerate(
                      [(3, 5, 'in', 'test'), (6, 10, 'July', 'how'), (11, 15, '2026', 'are you')])]
    items[1]['replies'] = [dict(id='reply', created_at='2026-11-30', text='Keep this discussion')]
    row['review_text_suggestions'] = items
    grouped = service.items_for(row)
    assert len(grouped) == 1 and grouped[0]['before_text'] == 'in July 2026'
    assert grouped[0]['after_text'] == 'test how are you' and len(grouped[0]['replies']) == 1
    assert all(matches(grouped[0], str(index)) for index in range(3))


def test_selected_replacement_is_one_atomic_suggestion_including_spaces_and_shared_words():
    before, after = '<p>Announced in July 2026.</p>', '<p>Announced test how are you.</p>'
    groups = [SuggestionGroup(before_start=10, before_end=22, after_start=10, after_end=26)]
    changes = grouped_changes(before, after, groups)
    assert len(changes) == 1
    assert changes[0]['before_html'] == 'in July 2026'
    assert changes[0]['after_html'] == 'test how are you'
    before, after = '<p>We started in July 2026.</p>', '<p>We started in August 2026.</p>'
    groups = [SuggestionGroup(before_start=11, before_end=23, after_start=11, after_end=25)]
    changes = grouped_changes(before, after, groups)
    assert len(changes) == 1 and changes[0]['before_html'] == 'in July 2026'
    assert changes[0]['after_html'] == 'in August 2026'
    before, after = '<p><b>🚁</b> in July 2026.</p>', '<p><strong>🚁</strong> test how are you.</p>'
    changes = grouped_changes(before, after, [SuggestionGroup(before_start=2, before_end=14, after_start=2, after_end=18)])
    assert len(changes) == 1 and changes[0]['before_html'] == 'in July 2026'


def test_legacy_word_diffs_merge_whitespace_and_untrusted_groups_cannot_hide_changes():
    before, after = '<p>in July 2026</p>', '<p>test how are you</p>'
    assert len(grouped_changes(before, after, [])) == 1
    forged = [SuggestionGroup(before_start=0, before_end=2, after_start=0, after_end=4)]
    changes = grouped_changes(before, after, forged)
    assert len(changes) == 1 and changes[0]['after_html'] == 'test how are you'
    changes = grouped_changes('<p>Keep this.</p>', '<p>Keep this.</p><p>Added paragraph.</p>', [])
    assert len(changes) == 1 and changes[0]['before_html'] == '' and changes[0]['after_html'] == '<p>Added paragraph.</p>'
    changes = grouped_changes('<p>Delete this.</p><p>Keep this.</p>', '<p>Keep this.</p>', [])
    assert len(changes) == 1 and changes[0]['before_html'] == '<p>Delete this.</p>' and changes[0]['after_html'] == ''


def test_second_reviewer_waits_with_owner_name_and_stale_owner_cannot_save_after_takeover():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            bob, bob_session = uuid4(), uuid4()
            with pytest.raises(HTTPException) as error:
                await sessions.change_session(row['id'], bob, TextEditSessionRequest(session_id=bob_session, action='acquire'))
            assert error.value.status_code == 423 and 'Test Reviewer' in error.value.detail
            state = await service.get_state(row['id'], bob)
            assert state.editing['owner_id'] == str(reviewer) and 'session_id' not in state.editing
            await sessions.change_session(row['id'], bob, TextEditSessionRequest(session_id=bob_session, action='release'))
            assert sessions.active_session(row)['owner_id'] == str(reviewer)
            row['review_text_edit_session']['expires_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            state = await sessions.change_session(row['id'], bob, TextEditSessionRequest(session_id=bob_session, action='acquire'))
            assert state.editing['owner_id'] == str(bob)
            with pytest.raises(HTTPException) as error:
                await service.save_suggestions(row['id'], reviewer, save_request(revision=state.revision, text='New phrase. Second phrase.', html='<p>New phrase.</p><p>Second phrase.</p>'))
            assert error.value.status_code == 423 and row['caption_text'].startswith('Old')
            await sessions.change_session(row['id'], bob, TextEditSessionRequest(session_id=bob_session, action='release'))
            assert sessions.active_session(row) is None
    asyncio.run(run())


def test_simultaneous_acquires_have_one_winner_and_expired_renewal_does_not_reacquire():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            row['review_text_edit_session'] = None
            actors = [(reviewer, uuid4()), (uuid4(), uuid4())]
            results = await asyncio.gather(*(sessions.change_session(row['id'], actor, TextEditSessionRequest(session_id=token, action='acquire')) for actor, token in actors), return_exceptions=True)
            assert sum(not isinstance(result, Exception) for result in results) == 1
            assert sum(isinstance(result, HTTPException) and result.status_code == 423 for result in results) == 1
            owner, token = next((actor, token) for actor, token in actors if str(actor) == sessions.active_session(row)['owner_id'])
            row['review_text_edit_session']['expires_at'] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
            with pytest.raises(HTTPException) as error:
                await sessions.change_session(row['id'], owner, TextEditSessionRequest(session_id=token, action='renew'))
            assert error.value.status_code == 423
    asyncio.run(run())


def test_replies_from_multiple_reviewers_preserve_each_other_and_do_not_invalidate_open_editor():
    async def run():
        async with environment() as (row, conn, creator, reviewer, _):
            state = await service.get_state(row['id'], reviewer)
            state = await service.save_suggestions(row['id'], reviewer, save_request(revision=state.revision, text='New phrase. Second phrase.', html='<p>New phrase.</p><p>Second phrase.</p>'))
            item_id = state.suggestions[0]['id']
            alice, alice_session = uuid4(), uuid4()
            state = await sessions.change_session(row['id'], alice, TextEditSessionRequest(session_id=alice_session, action='acquire'))
            revision = state.revision
            requests = [TextSuggestionReply(client_id=uuid4(), text=text) for text in ('Please confirm this date.', 'The press release confirms it.')]
            await asyncio.gather(discussion.add_reply(row['id'], item_id, reviewer, requests[0]), discussion.add_reply(row['id'], item_id, alice, requests[1]))
            state = await service.get_state(row['id'], alice)
            assert len(state.suggestions[0]['replies']) == 2 and state.revision == revision
            assert not service.suggestions_changed(dict(row, review_text_suggestions=[dict(row['review_text_suggestions'][0], replies=[])]), row)
            await discussion.add_reply(row['id'], item_id, reviewer, requests[0])
            assert len(row['review_text_suggestions'][0]['replies']) == 2
            data = save_request(revision=revision, text='Old phrase. Final phrase.', html='<p>Old phrase.</p><p>Final phrase.</p>')
            data.edit_session = alice_session
            state = await service.save_suggestions(row['id'], alice, data)
            assert len(state.suggestions) == 2 and len(state.suggestions[0]['replies']) == 2
            assert state.editing is None
            # Creators participate during live feedback; their replies must preserve the editor revision too.
            creator_reply = TextSuggestionReply(client_id=uuid4(), text='Thanks, checking this.')
            state = await discussion.add_reply(row['id'], item_id, creator, creator_reply)
            assert len(state.suggestions[0]['replies']) == 3 and state.revision == revision
            assert state.suggestions[0]['replies'][-1]['author_id'] == str(creator)
            await discussion.add_reply(row['id'], item_id, creator, creator_reply)
            assert len(row['review_text_suggestions'][0]['replies']) == 3
            row['status'] = 'CHANGES_REQUESTED'
            state = await discussion.add_reply(row['id'], item_id, creator, TextSuggestionReply(client_id=uuid4(), text='Thanks, checked.'))
            assert len(state.suggestions[0]['replies']) == 4
    asyncio.run(run())
