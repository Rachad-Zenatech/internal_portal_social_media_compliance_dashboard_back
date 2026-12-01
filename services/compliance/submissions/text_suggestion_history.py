"""Durable, creator-only undo/redo for decisions; never replace newer text or replies."""
import json
from uuid import uuid4
from fastapi import HTTPException
from postgresql_db.database import get_pool
from . import text_suggestion_diff as rich
from .creator_review_text import may_decide

FIELDS = ("status", "start", "end", "before_html", "after_html", "before_text", "after_text", "formatting",
          "document_hash", "resolved_by", "resolved_at", "resolved_via", "resolution_note",
          "original_before_text", "original_after_text", "operation_grouped", "merged_ids")
LIMIT = 20


def history_for(row):
    value = row.get("review_text_decision_history") or {}
    return json.loads(value) if isinstance(value, str) else value


def snapshot(row, items):
    captions = row.get("platform_captions") or {}
    if isinstance(captions, str):
        captions = json.loads(captions)
    return {"version": row["current_version"], "text": row.get("caption_text"), "html": row.get("caption_html"),
            "platforms": json.loads(json.dumps(captions)),
            "items": {item["id"]: {key: item[key] for key in FIELDS if key in item} for item in items}}


def fingerprint(value):
    return rich.fingerprint(json.dumps(value, sort_keys=True, default=str))


def revision(row, items):
    history = history_for(row)
    return fingerprint([snapshot(row, items), [entry["id"] for entry in history.get("undo", [])],
                        [entry["id"] for entry in history.get("redo", [])]])


def capabilities(row, items, user_id):
    from .text_edit_session import active_session
    history, current = history_for(row), fingerprint(snapshot(row, items))
    allowed = may_decide(row, user_id) and not active_session(row)
    undo, redo = history.get("undo", []), history.get("redo", [])
    return {"can_undo": bool(allowed and undo and fingerprint(undo[-1]["after"]) == current),
            "can_redo": bool(allowed and redo and fingerprint(redo[-1]["before"]) == current),
            "history_revision": revision(row, items) if allowed else None}


async def record(conn, row, before, items, user_id, suggestion_id, decision):
    history = history_for(row)
    entry = {"id": str(uuid4()), "actor": str(user_id), "suggestion_id": suggestion_id, "decision": decision,
             "before": before, "after": snapshot(row, items)}
    history = {"undo": [*history.get("undo", []), entry][-LIMIT:], "redo": []}
    await conn.execute("UPDATE content_submissions SET review_text_decision_history=$2::jsonb WHERE id=$1",
                       row["id"], json.dumps(history, default=str))
    row["review_text_decision_history"] = history


def restored_items(items, saved):
    # Preserve replies and authorship added since the decision. Only decision/anchor fields are reversed.
    for item in items:
        fields = saved["items"][item["id"]]
        for key in FIELDS:
            item.pop(key, None)
        item.update(fields)
    return items


async def restore_text(conn, row, saved, user_id):
    if (row.get("caption_text"), row.get("caption_html"), snapshot(row, [])["platforms"]) == (saved["text"], saved["html"], saved["platforms"]):
        return
    await conn.execute("""UPDATE content_submissions SET caption_text=$2, caption_html=$3, platform_captions=$4::jsonb,
        updated_by=$5, updated_at=clock_timestamp(), content_edited_at=clock_timestamp(), latest_check=NULL WHERE id=$1""",
                       row["id"], saved["text"], saved["html"], json.dumps(saved["platforms"]), user_id)
    row.update(caption_text=saved["text"], caption_html=saved["html"], platform_captions=saved["platforms"])


async def change(submission_id, user_id, data):
    from . import submission_service as subs
    from .post_text_review import require_same_assignment
    from .text_edit_session import require_finished
    from .text_suggestion_service import items_for, state_for
    visible = await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    async with get_pool().acquire() as conn:
        async with conn.transaction():
            await conn.execute("SET LOCAL lock_timeout = '8s'")
            row = await conn.fetchrow("SELECT * FROM content_submissions WHERE id=$1 AND deleted_at IS NULL FOR UPDATE", submission_id)
            require_same_assignment(visible, row)
            if not may_decide(row, user_id):
                raise HTTPException(403, "Only the creator can undo or redo suggestion decisions while this post is editable.")
            require_finished(row)
            items, updated = items_for(row), dict(row)
            if data.revision != revision(row, items):
                raise HTTPException(409, "The post changed. Refresh before using Undo or Redo; newer edits have been kept.")
            source, target = ("undo", "redo") if data.action == "UNDO" else ("redo", "undo")
            history = history_for(row)
            if not capabilities(row, items, user_id)["can_" + source]:
                raise HTTPException(409, "This decision cannot be reversed because newer edits or suggestions must be kept.")
            entry = history[source].pop()
            saved = entry["before" if source == "undo" else "after"]
            await restore_text(conn, updated, saved, user_id)
            items = restored_items(items, saved)
            history.setdefault(target, []).append(entry)
            await conn.execute("""UPDATE content_submissions SET review_text_suggestions=$2::jsonb,
                review_text_decision_history=$3::jsonb WHERE id=$1""", submission_id, json.dumps(items), json.dumps(history))
            await subs._add_event(conn, submission_id, "TEXT_SUGGESTION_" + data.action,
                                  "Creator " + ("undid" if source == "undo" else "redid") + " a suggestion decision", user_id,
                                  {"version": row["current_version"], "suggestion_id": entry["suggestion_id"], "decision": entry["decision"]})
            updated.update(review_text_suggestions=items, review_text_decision_history=history)
            return await state_for(conn, updated, user_id)
