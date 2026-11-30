"""Review delegation: a reviewer hands a post in review to someone else.

The delegate is added to the post's reviewers, so it shows in their queue and they can decide on it. The delegator
stays on it: they keep seeing its status and can still decide. One approval from anyone on it approves it. Every
hand-off is kept, for the Delegations page.
"""

from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from fastapi import HTTPException

from models.compliance.submission_model import DelegateRequest, Delegation, DelegationDirection, Submission
from postgresql_db.database import fetch_all, get_pool
from services.shared.core.audit_service import log_audit_event


def extend(approver_ids: List[UUID], edges: List[Tuple[UUID, UUID]]) -> List[UUID]:
    """Named final approvers plus whoever they delegated the post to (and on down the chain)."""
    result = list(approver_ids)
    if not result:
        return result
    changed = True
    while changed:
        changed = False
        for frm, to in edges:
            if frm in result and to and to not in result:
                result.append(to)
                changed = True
    return result


async def edges_for(submission_ids: List[UUID]) -> Dict[UUID, List[Tuple[UUID, UUID]]]:
    """Each post's hand-offs as (from, to) pairs, for many posts in one query."""
    if not submission_ids:
        return {}
    rows = await fetch_all(
        "SELECT submission_id, from_user_id, to_user_id FROM content_review_delegations "
        "WHERE submission_id = ANY($1::uuid[]) ORDER BY created_at",
        list(submission_ids),
    )
    out: Dict[UUID, List[Tuple[UUID, UUID]]] = {}
    for r in rows:
        out.setdefault(r["submission_id"], []).append((r["from_user_id"], r["to_user_id"]))
    return out


async def with_delegates(submission_id: UUID, approver_ids: List[UUID]) -> List[UUID]:
    if not approver_ids:
        return approver_ids
    return extend(approver_ids, (await edges_for([submission_id])).get(submission_id, []))


async def has_delegated(submission_id: UUID, version: int, user_id: UUID) -> bool:
    """Whether this person already delegated this version of the post (each person delegates a version once)."""
    rows = await fetch_all(
        "SELECT 1 FROM content_review_delegations WHERE submission_id = $1 AND version_number = $2 AND from_user_id = $3",
        submission_id, version, user_id,
    )
    return bool(rows)


async def delegated_by(user_id: UUID, versions: Dict[UUID, int]) -> set:
    """Of these posts ({id: current version}), the ones this person already delegated at that version."""
    if not versions:
        return set()
    rows = await fetch_all(
        "SELECT submission_id, version_number FROM content_review_delegations "
        "WHERE from_user_id = $1 AND submission_id = ANY($2::uuid[])",
        user_id, list(versions),
    )
    return {r["submission_id"] for r in rows if versions.get(r["submission_id"]) == r["version_number"]}


async def delegate(submission_id: UUID, user_id: UUID, req: DelegateRequest) -> Submission:
    from services.compliance.submissions import submission_service as subs
    await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    raise HTTPException(403, "Reviews are suggestion-only. The creator chooses who receives the post.")


_SELECT = """
    SELECT d.id, d.submission_id, d.version_number, d.from_user_id, d.to_user_id, d.note, d.created_at,
           s.reference_code, s.title, s.content_type, s.status, s.current_version,
           fu.full_name AS from_user_name, tu.full_name AS to_user_name,
           j.decision, j.decided_at, du.full_name AS decided_by_name
    FROM content_review_delegations d
    JOIN content_submissions s ON s.id = d.submission_id AND s.deleted_at IS NULL
    LEFT JOIN users fu ON fu.id = d.from_user_id
    LEFT JOIN users tu ON tu.id = d.to_user_id
    LEFT JOIN content_review_jobs j ON j.submission_id = d.submission_id AND j.version_number = d.version_number
    LEFT JOIN users du ON du.id = j.decided_by
"""


def _out(r: Dict[str, Any]) -> Delegation:
    return Delegation(**{k: r[k] for k in Delegation.model_fields if k in r.keys()})


async def list_delegations(user_id: UUID, direction: DelegationDirection = "all") -> List[Delegation]:
    """Hand-offs the user made or received, newest first, with where each post stands now."""
    where = {
        "by_me": "d.from_user_id = $1",
        "to_me": "d.to_user_id = $1",
        "all": "(d.from_user_id = $1 OR d.to_user_id = $1)",
    }[direction]
    from services.compliance.submissions.review_hierarchy_service import managed_reviewers_sql
    if direction == "all":
        where += f" OR d.from_user_id = ANY({managed_reviewers_sql('$1')}) OR d.to_user_id = ANY({managed_reviewers_sql('$1')})"
    rows = await fetch_all(_SELECT + f" WHERE {where} ORDER BY d.created_at DESC LIMIT 500", user_id)
    return [_out(r) for r in rows]


async def submission_delegations(submission_id: UUID, user_id: UUID) -> List[Delegation]:
    """Every hand-off on one post, for anyone who can open it."""
    from services.compliance.submissions import submission_service as subs

    await subs._get_owned_row(submission_id, user_id, manager_can_read=True)
    rows = await fetch_all(_SELECT + " WHERE d.submission_id = $1 ORDER BY d.created_at DESC", submission_id)
    return [_out(r) for r in rows]


async def delegation_count(user_id: UUID) -> Optional[int]:
    """Delegated-to-me posts still waiting for a decision, for the sidebar badge."""
    rows = await fetch_all(
        """
        SELECT count(DISTINCT d.submission_id) AS n FROM content_review_delegations d
        JOIN content_submissions s ON s.id = d.submission_id AND s.deleted_at IS NULL
        WHERE d.to_user_id = $1 AND s.status = 'IN_REVIEW' AND d.version_number = s.current_version
        """,
        user_id,
    )
    return rows[0]["n"] if rows else 0


def split_picked_reviewers(row, requested):
    """(who stays on the post, who was newly picked). A post sent back for changes keeps the reviewers and suggesting
    reviewers who asked for them: more people can be added, but nobody is taken off."""
    keep = row.get("status") == "CHANGES_REQUESTED" or row.get("script_status") in ("EDITS_PROPOSED", "CHANGES_REQUESTED", "APPROVED")
    kept = list(row.get("reviewer_ids") or []) if keep else []
    return kept, [r for r in dict.fromkeys(requested) if r not in kept]
