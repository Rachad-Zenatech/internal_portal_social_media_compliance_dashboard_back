import copy
import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4
from fastapi import HTTPException
from services.compliance.submissions import text_suggestion_history as history
from services.compliance.submissions import text_suggestion_service as service
from services.compliance.submissions import submission_service as subs
from services.compliance.submissions import text_suggestion_diff as rich


class SuggestionHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner,self.reviewer,self.post=uuid4(),uuid4(),uuid4()
        html="<p>Original <strong>word</strong>.</p><p>Keep this paragraph.</p>"
        first=dict(id=str(uuid4()),start=3,end=11,before_html="Original",after_html="Improved",before_text="Original",after_text="Improved",
                   formatting=False,document_hash=rich.fingerprint(html),version=1,platform=None,status="PENDING",author_id=str(self.reviewer),
                   author_name="Reviewer",created_at=datetime.now(timezone.utc).isoformat(),replies=[],operation_grouped=True)
        self.first,self.second=first["id"],str(uuid4())
        second={**first,"id":self.second,"after_html":"Different","after_text":"Different","replies":[]}
        self.row=dict(id=self.post,created_by=self.owner,status="IN_REVIEW",current_version=1,caption_text=rich.plain(html),caption_html=html,
                      approval_needed_by=datetime.now(timezone.utc)+timedelta(hours=1),platforms=["FACEBOOK"],platform_captions={},
                      review_text_suggestions=[first,second],review_text_decision_history={},review_text_edit_session=None,files=["photo"])
        self.original=copy.deepcopy(self.row)
        self.conn=MagicMock()
        self.conn.execute=AsyncMock(side_effect=self.execute)
        self.conn.fetchrow=AsyncMock(side_effect=lambda *args:copy.deepcopy(self.row))
        self.conn.transaction.return_value.__aenter__=AsyncMock()
        self.conn.transaction.return_value.__aexit__=AsyncMock(return_value=False)
        self.pool=MagicMock()
        self.pool.acquire.return_value.__aenter__=AsyncMock(return_value=self.conn)
        self.pool.acquire.return_value.__aexit__=AsyncMock(return_value=False)
        self.patches=[patch.object(history,"get_pool",return_value=self.pool),patch.object(service,"get_pool",return_value=self.pool),
                      patch.object(subs,"_get_owned_row",AsyncMock(side_effect=lambda *a,**kw:copy.deepcopy(self.row))),
                      patch.object(subs,"_add_event",AsyncMock()),patch.object(service,"may_edit_text",AsyncMock(return_value=False))]
        for entry in self.patches:entry.start()
        self.addCleanup(lambda:[entry.stop() for entry in reversed(self.patches)])

    async def execute(self,sql,*args):
        if "SET caption_text=" in sql:
            self.row.update(caption_text=args[1],caption_html=args[2])
            if "platform_captions=$4" in sql:self.row["platform_captions"]=json.loads(args[3])
        if "SET review_text_decision_history=" in sql:self.row["review_text_decision_history"]=json.loads(args[1])
        if "SET review_text_suggestions=" in sql:
            self.row["review_text_suggestions"]=json.loads(args[1])
            if "review_text_decision_history=$3" in sql:self.row["review_text_decision_history"]=json.loads(args[2])
        return "UPDATE 1"

    async def decide(self,decision="ACCEPTED",suggestion=None):
        before=service.document_for(self.row)[1]
        return await service.resolve_suggestion(self.post,suggestion or self.first,self.owner,
                SimpleNamespace(revision=rich.revision(self.row,before,[]),decision=decision))

    async def move(self,action,state,actor=None):
        return await history.change(self.post,actor or self.owner,SimpleNamespace(action=action,revision=state.history_revision))

    async def test_accept_undo_redo_preserves_rich_text_and_all_overlapping_anchors(self):
        accepted=await self.decide()
        self.assertTrue(accepted.can_undo)
        self.assertFalse(accepted.can_redo)
        self.assertIn("Improved",self.row["caption_html"])
        undone=await self.move("UNDO",accepted)
        self.assertEqual(self.row["caption_html"],self.original["caption_html"])
        self.assertEqual([s["status"] for s in undone.suggestions],["PENDING","PENDING"])
        self.assertEqual(undone.suggestions[1]["before_html"],"Original")
        self.assertTrue(undone.can_redo)
        redone=await self.move("REDO",undone)
        self.assertIn("Improved <strong>word</strong>",self.row["caption_html"])
        self.assertEqual(redone.suggestions[0]["status"],"ACCEPTED")
        self.assertEqual(redone.suggestions[1]["before_html"],"Improved")
        self.assertEqual(self.row["files"],["photo"])
        self.assertEqual(self.row["status"],"IN_REVIEW")
        self.assertEqual(self.row["current_version"],1)

    async def test_reject_undo_redo_restores_status_without_rewriting_text(self):
        rejected=await self.decide("REJECTED")
        before_calls=len([c for c in self.conn.execute.call_args_list if "SET caption_text=" in c.args[0]])
        undone=await self.move("UNDO",rejected)
        self.assertEqual(undone.suggestions[0]["status"],"PENDING")
        redone=await self.move("REDO",undone)
        self.assertEqual(redone.suggestions[0]["status"],"REJECTED")
        self.assertEqual(len([c for c in self.conn.execute.call_args_list if "SET caption_text=" in c.args[0]]),before_calls)

    async def test_replies_added_after_accept_survive_undo_and_redo(self):
        state=await self.decide()
        self.row["review_text_suggestions"][0]["replies"]=[dict(id="later",text="Keep this discussion")]
        state=await self.move("UNDO",state)
        state=await self.move("REDO",state)
        self.assertEqual(state.suggestions[0]["replies"][0]["id"],"later")

    async def test_multiple_decisions_undo_and_redo_in_order(self):
        await self.decide()
        state=await self.decide("REJECTED",self.second)
        state=await self.move("UNDO",state)
        self.assertEqual([s["status"] for s in state.suggestions],["ACCEPTED","PENDING"])
        state=await self.move("UNDO",state)
        self.assertEqual([s["status"] for s in state.suggestions],["PENDING","PENDING"])
        state=await self.move("REDO",state)
        state=await self.move("REDO",state)
        self.assertEqual([s["status"] for s in state.suggestions],["ACCEPTED","REJECTED"])

    async def test_new_decision_clears_redo(self):
        state=await self.decide()
        await self.move("UNDO",state)
        state=await self.decide("REJECTED")
        self.assertFalse(state.can_redo)
        self.assertEqual(len(self.row["review_text_decision_history"]["undo"]),1)

    async def test_newer_text_or_suggestions_are_never_overwritten(self):
        state=await self.decide()
        self.row["caption_text"]="New creator edit"
        with self.assertRaises(HTTPException) as failure:await self.move("UNDO",state)
        self.assertEqual(failure.exception.status_code,409)
        self.assertEqual(self.row["caption_text"],"New creator edit")
        self.row["caption_text"]=state.text
        self.row["review_text_suggestions"].append({**self.row["review_text_suggestions"][1],"id":str(uuid4())})
        self.assertFalse(history.capabilities(self.row,service.items_for(self.row),self.owner)["can_undo"])

    async def test_reviewer_stale_requests_and_active_edit_session_are_blocked(self):
        state=await self.decide()
        with self.assertRaises(HTTPException) as failure:await self.move("UNDO",state,self.reviewer)
        self.assertEqual(failure.exception.status_code,403)
        self.row["review_text_edit_session"]={"owner_id":str(self.reviewer),"owner_name":"Reviewer","session_id":str(uuid4()),"expires_at":(datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()}
        with self.assertRaises(HTTPException) as failure:await self.move("UNDO",state)
        self.assertEqual(failure.exception.status_code,423)
        self.row["review_text_edit_session"]=None
        await self.move("UNDO",state)
        with self.assertRaises(HTTPException) as failure:await self.move("UNDO",state)
        self.assertEqual(failure.exception.status_code,409)

    async def test_history_is_available_after_reload_but_not_in_another_version_or_closed_post(self):
        state=await self.decide()
        self.row["review_text_decision_history"]=json.dumps(self.row["review_text_decision_history"])
        self.assertTrue(history.capabilities(self.row,service.items_for(self.row),self.owner)["can_undo"])
        self.row["current_version"]=2
        self.assertFalse(history.capabilities(self.row,service.items_for(self.row),self.owner)["can_undo"])
        self.row["status"]="APPROVED"
        with self.assertRaises(HTTPException):await self.move("UNDO",state)


if __name__=="__main__":unittest.main()
