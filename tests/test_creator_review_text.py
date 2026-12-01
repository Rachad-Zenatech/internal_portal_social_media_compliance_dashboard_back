import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from fastapi import HTTPException
from models.compliance.text_suggestion_model import TextSuggestionSave, TextSuggestionDecision
from services.compliance.submissions import creator_review_text as flow
from services.compliance.submissions import text_suggestion_service as suggestions
from services.compliance.submissions import text_suggestion_diff as rich
from services.compliance.submissions import submission_service as subs


class CreatorReviewTextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner, self.reviewer, self.post = uuid4(), uuid4(), uuid4()
        self.session = uuid4()
        self.before = "<p>Original text.</p><p>Second paragraph.</p>"
        self.row = dict(id=self.post, created_by=self.owner, status="IN_REVIEW", current_version=2,
                        approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1),
                        caption_text=rich.plain(self.before), caption_html=self.before, platforms=["FACEBOOK"],
                        review_text_suggestions=[], files=["unchanged-photo"],
                        review_text_edit_session=dict(owner_id=str(self.owner), owner_name="Creator",
                            session_id=str(self.session), expires_at=(datetime.now(timezone.utc)+timedelta(seconds=90)).isoformat()))

    def item(self, before="Original", after="Better"):
        start = self.before.index(before)
        return dict(id=str(uuid4()), start=start, end=start+len(before), before_html=before, after_html=after,
                    before_text=before, after_text=after, document_hash=rich.fingerprint(self.before),
                    version=2, platform=None, status="PENDING", author_id=str(self.reviewer),
                    author_name="Reviewer", created_at=datetime.now(timezone.utc).isoformat(), formatting=False, replies=[])

    def request(self, html=None, **kwargs):
        html = html or self.before.replace("Second", "Updated")
        return TextSuggestionSave(text=rich.plain(html), html=html, revision=rich.revision(self.row,self.before,[]),
                                  edit_session=self.session, **kwargs)

    def pool(self):
        conn = MagicMock()
        conn.execute = AsyncMock()
        conn.fetchrow = AsyncMock(return_value=self.row)
        conn.transaction.return_value.__aenter__ = AsyncMock()
        conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
        pool = MagicMock()
        pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        return pool, conn

    def test_only_creator_can_edit_during_window_and_media_stays_locked(self):
        self.assertTrue(flow.may_edit(self.row,self.owner))
        self.assertTrue(flow.may_decide(self.row,self.owner))
        self.assertFalse(flow.may_edit(self.row,self.reviewer))
        self.assertFalse(flow.may_decide(self.row,self.reviewer))
        with self.assertRaises(HTTPException): subs._require_editable(self.row)
        self.row["approval_needed_by"] = datetime.now(timezone.utc)-timedelta(seconds=1)
        self.assertFalse(flow.may_edit(self.row,self.owner))
        self.assertFalse(flow.may_decide(self.row,self.owner))
        self.row["status"] = "CHANGES_REQUESTED"
        self.assertTrue(flow.may_decide(self.row,self.owner))
        self.assertFalse(flow.may_edit(self.row,self.owner))

    def test_creator_checks_are_locked_until_review_is_released(self):
        with self.assertRaises(HTTPException) as failure: flow.require_workflow_released(self.row,self.owner)
        self.assertEqual(failure.exception.status_code,409)
        flow.require_workflow_released(self.row,self.reviewer)
        self.row["status"]="CHANGES_REQUESTED"
        flow.require_workflow_released(self.row,self.owner)

    async def test_creator_compliance_and_sentiment_routes_reject_before_review_end(self):
        from services.compliance.submissions import post_text_review, manual_check_service
        with patch.object(subs,"_get_owned_row",AsyncMock(return_value=self.row)):
            with self.assertRaises(HTTPException) as failure: await post_text_review.check_row(self.post,self.owner)
            self.assertEqual(failure.exception.status_code,409)
            with self.assertRaises(HTTPException) as failure: await manual_check_service.require_sentiment_ready(self.post,self.owner)
            self.assertEqual(failure.exception.status_code,409)

    def test_unrelated_creator_edit_keeps_proposal_applicable(self):
        item=self.item("Second", "Other")
        after=self.before.replace("Original", "New original")
        flow.rebase_pending(self.row,[item],None,self.before,after,self.owner)
        self.assertEqual(after[item["start"]:item["end"]],"Second")
        self.assertEqual(item["document_hash"],rich.fingerprint(after))
        self.assertEqual(item["status"],"PENDING")

    def test_overlapping_creator_edit_keeps_reviewer_alternative_and_replies(self):
        item=self.item(); item["replies"]=[dict(id="reply",text="Please consider this")]
        after=self.before.replace("Original","Creator wording")
        flow.rebase_pending(self.row,[item],None,self.before,after,self.owner)
        self.assertEqual(item["status"],"PENDING")
        self.assertEqual(after[item["start"]:item["end"]],item["before_html"])
        self.assertEqual(item["after_html"],"Better")
        self.assertEqual(item["replies"][0]["id"],"reply")
        accepted=rich.apply_change(after,item,[item])
        self.assertIn("Better text",accepted)
        self.assertIn("Second paragraph",accepted)

    async def save(self, request, actor=None):
        pool,conn=self.pool()
        async def state(_conn,row,_user,_platform): return row
        with patch.object(flow,"get_pool",return_value=pool), patch.object(subs,"_get_owned_row",AsyncMock(return_value=self.row)), patch.object(subs,"_add_event",AsyncMock()), patch.object(suggestions,"state_for",side_effect=state):
            result=await flow.save_text(self.post,actor or self.owner,request)
        return result,conn

    async def test_save_preserves_media_review_status_and_version(self):
        self.row["review_text_suggestions"]=[self.item()]
        result,conn=await self.save(self.request())
        self.assertIn("Updated paragraph",result["caption_html"])
        self.assertEqual(result["files"],["unchanged-photo"])
        self.assertEqual(result["status"],"IN_REVIEW")
        self.assertEqual(result["current_version"],2)
        self.assertIsNone(result["review_text_edit_session"])
        sql=" ".join(call.args[0] for call in conn.execute.call_args_list)
        self.assertIn("FOR UPDATE",conn.fetchrow.call_args.args[0])
        self.assertIn("latest_check=NULL",sql)
        self.assertNotIn("SET status",sql)
        self.assertNotIn("content_submission_files",sql)

    async def test_noop_save_keeps_existing_check(self):
        _,conn=await self.save(self.request(self.before))
        self.assertNotIn("latest_check=NULL"," ".join(call.args[0] for call in conn.execute.call_args_list))

    async def test_non_owner_wrong_lease_stale_revision_and_closed_window_cannot_write(self):
        with self.assertRaises(HTTPException) as failure: await self.save(self.request(),self.reviewer)
        self.assertEqual(failure.exception.status_code,403)
        request=self.request(); request.edit_session=uuid4()
        with self.assertRaises(HTTPException) as failure: await self.save(request)
        self.assertEqual(failure.exception.status_code,423)
        request=self.request(); request.revision="stale"
        with self.assertRaises(HTTPException) as failure: await self.save(request)
        self.assertEqual(failure.exception.status_code,409)
        self.row["approval_needed_by"]=datetime.now(timezone.utc)-timedelta(seconds=1)
        with self.assertRaises(HTTPException) as failure: await self.save(self.request())
        self.assertEqual(failure.exception.status_code,403)

    async def test_creator_can_see_and_decide_live_suggestions(self):
        self.row["review_text_suggestions"]=[self.item()]
        with patch.object(suggestions,"may_edit_text",AsyncMock(return_value=False)):
            result=await suggestions.state_for(None,self.row,self.owner)
        self.assertTrue(result.can_edit_text)
        self.assertTrue(result.can_resolve)
        self.assertTrue(result.can_reply)
        self.assertEqual(len(result.suggestions),1)

    async def test_accept_waits_for_current_editor_and_reviewer_cannot_decide(self):
        item=self.item();self.row["review_text_suggestions"]=[item]
        pool,_=self.pool()
        data=TextSuggestionDecision(revision=rich.revision(self.row,self.before,[]),decision="ACCEPTED")
        with patch.object(suggestions,"get_pool",return_value=pool),patch.object(subs,"_get_owned_row",AsyncMock(return_value=self.row)):
            with self.assertRaises(HTTPException) as failure: await suggestions.resolve_suggestion(self.post,item["id"],self.owner,data)
            self.assertEqual(failure.exception.status_code,423)
            with self.assertRaises(HTTPException) as failure: await suggestions.resolve_suggestion(self.post,item["id"],self.reviewer,data)
            self.assertEqual(failure.exception.status_code,403)

    async def test_creator_accept_and_reject_during_review_keep_the_post_in_review(self):
        for decision in ("ACCEPTED","REJECTED"):
            with self.subTest(decision=decision):
                item=self.item();self.row["review_text_suggestions"]=[item];self.row["review_text_edit_session"]=None
                pool,_=self.pool()
                data=TextSuggestionDecision(revision=rich.revision(self.row,self.before,[]),decision=decision)
                async def state(_conn,row,_user,_platform): return row
                with patch.object(suggestions,"get_pool",return_value=pool),patch.object(subs,"_get_owned_row",AsyncMock(return_value=self.row)),patch.object(subs,"_add_event",AsyncMock()),patch.object(suggestions,"state_for",side_effect=state):
                    result=await suggestions.resolve_suggestion(self.post,item["id"],self.owner,data)
                self.assertEqual(result["status"],"IN_REVIEW")
                self.assertEqual(result["review_text_suggestions"][0]["status"],decision)
                self.assertEqual(result["caption_html"],self.before.replace("Original","Better") if decision=="ACCEPTED" else self.before)


if __name__=="__main__": unittest.main()
