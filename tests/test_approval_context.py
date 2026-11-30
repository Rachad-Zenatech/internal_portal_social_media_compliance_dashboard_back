import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from models.compliance.compliance_model import ComplianceRule
from services.compliance.evaluation import approval_context, claim_checks, context_candidates, context_evaluator


def approval_rule(mode="CONTEXT"):
    now = datetime.now(timezone.utc)
    return ComplianceRule(
        id=uuid4(), rule_number="Rule 26", title="Approval claims", category="Regulatory Claims",
        summary="Approval claims must identify their issuer and scope.", evaluation_mode=mode,
        evaluation_guidance="Distinguish operating guidance from claims of product approval.",
        created_at=now, updated_at=now,
    )


@pytest.mark.parametrize("text,decision", [
    ("If the conditions exceed the aircraft instructions or the authorized plan, the mission needs another approach.", "NO_VIOLATION"),
    ("Our aircraft is officially authorized.", "VIOLATION"),
    ("If you need an approved aircraft, our aircraft is certified.", "VIOLATION"),
])
def test_builtin_approval_is_judged_using_configured_rule_and_complete_text(monkeypatch, text, decision):
    rule = approval_rule()
    findings = claim_checks.find_claims(text)
    finding = next(item for item in findings if item.rule_number == "Rule 26")
    candidates = context_candidates.for_post([], SimpleNamespace(text=text), [rule], findings)
    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate.finding is finding
    assert candidate.rule is rule
    assert candidate.context == text
    payload = context_evaluator._item(0, candidate)
    assert payload["rule"]["judge_this_way"] == rule.evaluation_guidance
    assert "no breach established" in payload["what_was_found"]

    result = context_evaluator._Result(
        id="0", status=decision, matched_text=text, confidence=0.99,
        reasoning="Operational guidance." if decision == "NO_VIOLATION" else "Unsupported approval claim.",
    )
    judge = AsyncMock(return_value=({0: result}, "test-model"))
    monkeypatch.setattr(context_evaluator, "_judge", judge)
    monkeypatch.setattr(context_evaluator.finding_precedent_service, "similar", AsyncMock(return_value=[]))
    asyncio.run(context_evaluator.evaluate(candidates, text))
    judge.assert_awaited_once()
    assert finding.status == ("CLEARED" if decision == "NO_VIOLATION" else "VIOLATION")
    assert (finding.penalty == 0) == (decision == "NO_VIOLATION")


def test_other_builtin_findings_are_unchanged_and_approval_is_not_queued_twice():
    rule = approval_rule()
    text = "Our certified aircraft is now deployed."
    findings = claim_checks.find_claims(text)
    candidates = []
    approval_context.include([rule], findings, candidates, text)
    approval_context.include([rule], findings, candidates, text)
    assert len(candidates) == 1
    assert candidates[0].finding.rule_number == "Rule 26"
    other = next(item for item in findings if item.rule_number == "Rule 2")
    assert other.status == "VIOLATION"
    assert other.evaluation is None


@pytest.mark.parametrize("rules", [[], [approval_rule("RULE")]])
def test_requires_a_configured_context_rule(rules):
    findings = claim_checks.find_claims("Our aircraft is certified.")
    candidates = []
    approval_context.include(rules, findings, candidates, "Our aircraft is certified.")
    assert candidates == []


def test_unavailable_context_review_does_not_confirm_an_approval_violation():
    text = "Follow the authorized plan."
    findings = claim_checks.find_claims(text)
    candidates = []
    approval_context.include([approval_rule()], findings, candidates, text)
    context_evaluator._apply(candidates[0], None, None, False)
    assert findings[0].status == "NEEDS_REVIEW"
    assert findings[0].penalty == 0
