"""Shared script highlights & comments backed by Share Document (single source of truth).

Social Media Compliance never stores a second copy of script annotations: it reads them from Share Document when a
script opens, proxies writes/replies/resolves/deletes to Share Document on behalf of the signed-in user (by email),
and relays live updates to open Social Media clients via `script_doc_realtime` (both immediately on local proxy writes
and when Share Document publishes `script.annotation.*` events on Message Hub).
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import HTTPException

from postgresql_db.database import fetch_all, fetch_one
from services.compliance.evaluation import script_doc_realtime as realtime
from services.compliance.evaluation import script_doc_service as core
from services.compliance.evaluation import shared_script_service as shared


async def _user_email(user_id: UUID) -> str:
    row = await fetch_one("SELECT lower(email) AS email FROM users WHERE id = $1 AND deleted_at IS NULL", user_id)
    if not row or not row.get("email"):
        raise HTTPException(status_code=403, detail="Your account doesn't have an email address for shared comments")
    return str(row["email"])


async def _resolve_shared(doc_id: UUID, user_id: UUID, *, require_write: bool) -> tuple[str, str]:
    doc, _, access = await core.get_access(doc_id, user_id)
    if require_write and not access.can_note:
        raise HTTPException(status_code=403, detail="You can't highlight or comment on this script right now")
    share_id = doc.get("share_document_id") or await shared.ensure_shared_document(doc_id)
    if not share_id:
        raise HTTPException(status_code=503, detail="This script isn't connected to Share Document yet")
    email = await _user_email(user_id)
    return str(share_id), email


async def _local_user_ids_by_email(emails: List[str]) -> Dict[str, str]:
    clean = sorted({e.strip().lower() for e in emails if e and e.strip()})
    if not clean:
        return {}
    rows = await fetch_all(
        "SELECT id, lower(email) AS email FROM users WHERE lower(email) = ANY($1::text[]) AND deleted_at IS NULL",
        clean,
    )
    return {str(r["email"]): str(r["id"]) for r in rows}


def _to_doc_note(item: Dict[str, Any], id_by_email: Dict[str, str]) -> Dict[str, Any]:
    anchor = item.get("anchor") or {}
    author_email = (item.get("authorEmail") or "").strip().lower()
    body = (item.get("body") or "").strip()
    kind = item.get("kind") or ("comment" if body else "highlight")
    replies = [
        {
            "id": str(r.get("id", "")),
            "author_id": id_by_email.get((r.get("authorEmail") or "").strip().lower(), str(r.get("authorId") or "")),
            "author_name": r.get("authorName") or r.get("authorEmail") or "Someone",
            "author_email": r.get("authorEmail"),
            "text": r.get("body") or "",
            "created_at": r.get("createdAt") or "",
        }
        for r in (item.get("replies") or [])
    ]
    return {
        "id": str(item.get("id", "")),
        "kind": "comment" if kind == "comment" else "highlight",
        "quote": anchor.get("quotedText") or "",
        "start": int(anchor.get("startOffset") or 0),
        "text": body,
        "color": item.get("color") or "#f59e0b",
        "author_id": id_by_email.get(author_email, str(item.get("authorId") or "")),
        "author_name": item.get("authorName") or author_email or "Someone",
        "author_email": author_email or None,
        "created_at": item.get("createdAt") or "",
        "resolved": item.get("status") == "resolved",
        "replies": replies,
        "anchor": anchor,
        "source_app": item.get("sourceApp") or "share-document",
    }


def _raise_http(exc: shared.SharedScriptError) -> None:
    raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


def _broadcast_annotations(doc_id: UUID, event: str, annotation_id: Optional[str] = None) -> None:
    async def _send() -> None:
        try:
            await realtime.publish(
                doc_id,
                {"type": "annotations_changed", "event": event, "annotation_id": annotation_id},
            )
        except Exception:
            pass

    try:
        asyncio.get_running_loop().create_task(_send())
    except RuntimeError:
        pass


async def list_notes(doc_id: UUID, user_id: UUID) -> List[Dict[str, Any]]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=False)
    try:
        data = await shared.call("GET", f"/{share_id}/annotations", ["script_documents:read"], params={"email": email})
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    raw_items = data.get("annotations") or []
    emails = [i.get("authorEmail") or "" for i in raw_items]
    for i in raw_items:
        emails.extend((r.get("authorEmail") or "") for r in (i.get("replies") or []))
    id_by_email = await _local_user_ids_by_email(emails)
    return [_to_doc_note(item, id_by_email) for item in raw_items]


async def create_note(doc_id: UUID, user_id: UUID, payload: Dict[str, Any]) -> Dict[str, Any]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=True)
    quote = str(payload.get("quote") or "").strip()
    start = max(0, int(payload.get("start") or 0))
    body = str(payload.get("text") or payload.get("body") or "").strip()
    anchor_in = payload.get("anchor") or {}
    end = int(anchor_in.get("endOffset") if anchor_in.get("endOffset") is not None else start + len(quote))
    if end < start:
        end = start
    req_body = {
        "actor_email": email,
        "source_app": "social-media-compliance",
        "body": body,
        "color": str(payload.get("color") or "#f59e0b"),
        "category": payload.get("category"),
        "anchor": {
            "blockId": str(anchor_in.get("blockId") or "document"),
            "rowId": anchor_in.get("rowId"),
            "colIndex": anchor_in.get("colIndex"),
            "startOffset": start,
            "endOffset": end,
            "quotedText": quote,
            "quotePrefix": anchor_in.get("quotePrefix"),
            "quoteSuffix": anchor_in.get("quoteSuffix"),
        },
    }
    try:
        created = await shared.call("POST", f"/{share_id}/annotations", ["script_documents:write"], json=req_body)
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    note = _to_doc_note(created, {email: str(user_id)})
    _broadcast_annotations(doc_id, "annotation.created", note["id"])
    return note


async def update_note(doc_id: UUID, user_id: UUID, annotation_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=True)
    req_body: Dict[str, Any] = {"actor_email": email, "source_app": "social-media-compliance"}
    if "resolved" in payload and payload["resolved"] is not None:
        req_body["status"] = "resolved" if payload["resolved"] else "open"
    if "status" in payload and payload["status"] in ("open", "resolved"):
        req_body["status"] = payload["status"]
    if "text" in payload and payload["text"] is not None:
        req_body["body"] = str(payload["text"])
    elif "body" in payload and payload["body"] is not None:
        req_body["body"] = str(payload["body"])
    if "color" in payload and payload["color"] is not None:
        req_body["color"] = str(payload["color"])
    try:
        updated = await shared.call(
            "PATCH", f"/{share_id}/annotations/{annotation_id}", ["script_documents:write"], json=req_body
        )
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    emails = [updated.get("authorEmail") or ""] + [r.get("authorEmail") or "" for r in (updated.get("replies") or [])]
    id_by_email = await _local_user_ids_by_email(emails)
    note = _to_doc_note(updated, id_by_email)
    _broadcast_annotations(doc_id, "annotation.updated", note["id"])
    return note


async def delete_note(doc_id: UUID, user_id: UUID, annotation_id: str) -> Dict[str, Any]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=True)
    try:
        res = await shared.call(
            "DELETE",
            f"/{share_id}/annotations/{annotation_id}",
            ["script_documents:write"],
            params={"email": email, "source_app": "social-media-compliance"},
        )
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    _broadcast_annotations(doc_id, "annotation.deleted", annotation_id)
    return res


async def create_reply(doc_id: UUID, user_id: UUID, annotation_id: str, text: str) -> Dict[str, Any]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=True)
    req_body = {"actor_email": email, "source_app": "social-media-compliance", "body": text}
    try:
        reply = await shared.call(
            "POST", f"/{share_id}/annotations/{annotation_id}/replies", ["script_documents:write"], json=req_body
        )
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    author_email = (reply.get("authorEmail") or "").strip().lower()
    out = {
        "id": str(reply.get("id", "")),
        "author_id": str(user_id) if author_email == email else str(reply.get("authorId") or ""),
        "author_name": reply.get("authorName") or author_email or "Someone",
        "author_email": author_email or None,
        "text": reply.get("body") or "",
        "created_at": reply.get("createdAt") or "",
    }
    _broadcast_annotations(doc_id, "annotation.reply_created", annotation_id)
    return out


async def delete_reply(doc_id: UUID, user_id: UUID, annotation_id: str, reply_id: str) -> Dict[str, Any]:
    share_id, email = await _resolve_shared(doc_id, user_id, require_write=True)
    try:
        res = await shared.call(
            "DELETE",
            f"/{share_id}/annotations/{annotation_id}/replies/{reply_id}",
            ["script_documents:write"],
            params={"email": email, "source_app": "social-media-compliance"},
        )
    except shared.SharedScriptError as exc:
        _raise_http(exc)
    _broadcast_annotations(doc_id, "annotation.reply_deleted", annotation_id)
    return res
