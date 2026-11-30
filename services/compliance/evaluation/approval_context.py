"""Read built-in approval findings against the active Rule 26 in full context."""
from . import claim_checks, context_evaluator


def include(rules, findings, candidates, content):
    """Use the configured contextual rule rather than a built-in keyword verdict."""
    rule = next((item for item in rules if item.rule_number == "Rule 26"
                 and item.evaluation_mode == "CONTEXT"), None)
    if rule is None:
        return
    approval_id = next(check.rule_id for check in claim_checks.CHECKS if check.key == "unqualified-approval")
    for finding in findings:
        if finding.rule_id != approval_id:
            continue
        candidates[:] = [item for item in candidates if item.finding is not finding]
        candidates.append(context_evaluator.Candidate(
            finding, rule, finding.passage or content, content, trigger_only=True,
        ))
