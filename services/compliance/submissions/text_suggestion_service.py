"""Reviewers propose, creators accept/reject; proposed text never overwrites the original."""
import json
from datetime import datetime, timezone
from uuid import uuid4
from fastapi import HTTPException
from postgresql_db.database import get_pool
from models.compliance.text_suggestion_model import TextSuggestionState
from . import text_suggestion_diff as rich
from .text_suggestion_access import may_suggest_text as may_edit_text


def items_for(row):
    from .text_suggestion_legacy_groups import combine
    value = row.get("review_text_suggestions") or []
    return combine(json.loads(value) if isinstance(value, str) else value, row, document_for)


def pending_for(row):
    return [item for item in items_for(row) if item["status"] == "PENDING" and item["version"] == row["current_version"]]


def suggestions_changed(before, after):
    version = {"current_version": before.get("current_version", 0)}
    return rich.revision(version, "", items_for(before)) != rich.revision(version, "", items_for(after))


def document_for(row, platform=None):
    if platform and platform not in (row.get("platforms") or []):
        raise HTTPException(422, "That platform is not selected for this post.")
    text = row.get("caption_text") or ""
    if platform:
        from . import submission_service as subs
        text = subs._platform_captions(row).get(platform) or text
    return text, rich.canonical(text, None if platform else row.get("caption_html"))


async def state_for(conn, row, user_id, platform=None):
    from .text_edit_session import public_session
    from .text_suggestion_discussion import may_reply
    text, html = document_for(row, platform)
    items = [item for item in items_for(row) if item["version"] == row["current_version"]]
    can_suggest = await may_edit_text(row, user_id, conn)
    from .creator_review_text import may_decide, may_edit
    can_resolve = may_decide(row, user_id)
    can_reply = can_suggest or can_resolve or (row["status"] == "CHANGES_REQUESTED" and await may_reply(row, user_id, conn))
    visible = [dict(item, applicable=item.get("document_hash") == rich.fingerprint(document_for(row, item["platform"])[1]),
                    revision=rich.revision(row, document_for(row, item["platform"])[1], []),
                    can_withdraw=item["status"] == "PENDING" and item["author_id"] == str(user_id) and (can_suggest or can_reply))
               for item in items if row["status"] != "IN_REVIEW" or can_suggest or row["created_by"] == user_id or item["author_id"] == str(user_id)]
    from .text_suggestion_history import capabilities
    return TextSuggestionState(**capabilities(row, items_for(row), user_id), text=text, html=html, platform=platform, platforms=list(row.get("platforms") or []),
                               revision=rich.revision(row, html, []), can_suggest=can_suggest,
                               pending_count=len(pending_for(row)) if visible or can_resolve or can_suggest else 0,
                               editing=public_session(row), can_reply=can_reply,
                               can_resolve=can_resolve, can_edit_text=may_edit(row, user_id), suggestions=visible)


async def get_state(submission_id, user_id, platform=None):
    from . import submission_service as subs
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR SHARE", submission_id)
            from .post_text_review import require_same_assignment
            require_same_assignment(visible, row)
            return await state_for(conn, row, user_id, platform)


def require_revision(row, html, platform, expected):
    if expected != rich.revision(row, html, []):
        raise HTTPException(409, "The text or suggestions changed. Copy any unsaved edits, then reload the latest suggestions.")


async def save_suggestions(submission_id, user_id, data):
    from . import submission_service as subs
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            from .post_text_review import require_same_assignment
            require_same_assignment(visible, row)
            if not await may_edit_text(row, user_id, conn):
                raise HTTPException(403, "Text suggestions are closed or you do not have reviewer access.")
            from .text_edit_session import require_session
            require_session(row, user_id, data.edit_session)
            _, before = document_for(row, data.platform)
            require_revision(row, before, data.platform, data.revision)
            after = rich.canonical(data.text, data.html)
            if not rich.plain(after).strip():
                raise HTTPException(422, "Keep some text in the post before saving suggestions.")
            if " ".join(rich.plain(after).split()) != " ".join(data.text.split()):
                raise HTTPException(422, "The formatted text does not match the suggested wording. Please reload the editor.")
            from .text_suggestion_groups import grouped_changes
            changes = grouped_changes(before, after, data.groups)
            name = await conn.fetchval("SELECT full_name FROM users WHERE id=$1", user_id)
            stamp = datetime.now(timezone.utc).isoformat()
            added = [dict(change, id=str(uuid4()), author_id=str(user_id), author_name=name or "Reviewer",
                          created_at=stamp, status="PENDING", platform=data.platform, version=row["current_version"],
                          before_text=rich.plain(change["before_html"]), after_text=rich.plain(change["after_html"]),
                          document_hash=rich.fingerprint(before), operation_grouped=True) for change in changes]
            from .text_suggestion_alternatives import retain_authorship
            items = items_for(row)
            added = retain_authorship(items, added, user_id)
            await conn.execute("UPDATE content_submissions SET review_text_suggestions=$2::jsonb WHERE id=$1", submission_id, json.dumps(items))
            await conn.execute("UPDATE content_submissions SET review_text_edit_session=NULL WHERE id=$1", submission_id)
            if added:
                await subs._add_event(conn, submission_id, "TEXT_SUGGESTED", "Reviewer suggested text changes", user_id,
                                      {"version": row["current_version"], "suggestion_ids": [s["id"] for s in added]})
            return await state_for(conn, dict(row, review_text_suggestions=items, review_text_edit_session=None), user_id, data.platform)


async def resolve_suggestion(submission_id, suggestion_id, user_id, data):
    from . import submission_service as subs
    await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            if not row:
                raise HTTPException(404, "Submission not found.")
            withdrawing = data.decision == "WITHDRAWN"
            if not withdrawing and row["created_by"] != user_id:
                raise HTTPException(403, "Only this post's creator can accept or reject text suggestions.")
            from .creator_review_text import may_decide
            if not withdrawing and not may_decide(row, user_id):
                raise HTTPException(409, "The review window is closing. Wait for the post to return before deciding suggestions.")
            if data.decision == "ACCEPTED":
                from .text_edit_session import require_finished
                require_finished(row)
            items = items_for(row)
            from .text_suggestion_legacy_groups import matches
            item = next((s for s in items if matches(s, suggestion_id) and s["version"] == row["current_version"]), None)
            if not item:
                raise HTTPException(404, "Suggestion not found for this review round.")
            if withdrawing:
                from .text_suggestion_discussion import may_reply
                if item["author_id"] != str(user_id) or not await may_reply(row, user_id, conn):
                    raise HTTPException(403, "Only the author can remove their pending suggestion while discussion is open.")
            _, before = document_for(row, item["platform"])
            require_revision(row, before, item["platform"], data.revision)
            if item["status"] != "PENDING":
                raise HTTPException(409, "This suggestion has already been decided.")
            from .text_suggestion_history import snapshot, record
            before_decision = snapshot(row, items)
            updated = dict(row)
            if data.decision == "ACCEPTED":
                if item["document_hash"] != rich.fingerprint(before):
                    raise HTTPException(409, "The original text changed. Reject this suggestion or ask for an updated suggestion.")
                pending = [s for s in items if s["status"] == "PENDING" and s["platform"] == item["platform"] and s["version"] == row["current_version"]]
                after = rich.apply_change(before, item, pending)
                await persist_accepted(conn, updated, item, user_id, before, after)
                for other in pending:
                    if other.get("resolved_via") == item["id"]:
                        other["resolved_by"] = str(user_id)
            item.update(status=data.decision, resolved_by=str(user_id), resolved_at=datetime.now(timezone.utc).isoformat())
            await conn.execute("UPDATE content_submissions SET review_text_suggestions=$2::jsonb WHERE id=$1", submission_id, json.dumps(items))
            await subs._add_event(conn, submission_id, "TEXT_SUGGESTION_DECIDED", ("Author withdrew" if withdrawing else "Creator " + data.decision.lower()) + " a text suggestion", user_id,
                                  {"version": row["current_version"], "suggestion_id": item["id"], "decision": data.decision})
            updated["review_text_suggestions"] = items
            if not withdrawing:
                await record(conn, updated, before_decision, items, user_id, item["id"], data.decision)
            return await state_for(conn, updated, user_id, item["platform"])


async def persist_accepted(conn, row, item, user_id, before, after):
    from . import submission_service as subs
    text = rich.plain(after)
    if item["platform"]:
        captions = subs._platform_captions(row)
        captions[item["platform"]] = text
        await conn.execute("""UPDATE content_submissions SET platform_captions=$2::jsonb, updated_by=$3,
            content_edited_at=clock_timestamp(), updated_at=clock_timestamp(), latest_check=NULL WHERE id=$1""",
                           row["id"], json.dumps(captions), user_id)
        row["platform_captions"] = captions
    else:
        await conn.execute("""UPDATE content_submissions SET caption_text=$2, caption_html=$3, updated_by=$4,
            content_edited_at=clock_timestamp(), updated_at=clock_timestamp(), latest_check=NULL WHERE id=$1""", row["id"], text, after, user_id)
        row.update(caption_text=text, caption_html=after)
    await subs._add_event(conn, row["id"], "TEXT_SUGGESTION_APPLIED", "Creator applied a reviewer suggestion", user_id,
                          {"suggestion_id": item["id"], "version": row["current_version"], "platform": item["platform"],
                           "before": rich.plain(before), "after": text, "before_html": before, "after_html": after})


def require_resolved(row):
    if pending_for(row):
        raise HTTPException(422, "Accept or reject the remaining text suggestions before continuing.")
