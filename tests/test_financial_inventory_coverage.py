"""Financial occurrences omitted by AI extraction still receive source verification before deductions."""
import unittest
from unittest.mock import AsyncMock, patch

from models.compliance.compliance_model import SourceCheck
from services.compliance.evaluation import financial_evidence as financial, source_check_service as sources
from services.compliance.evaluation import source_claim_inventory, source_claim_coverage, newsroom_claim_sources
from services.compliance.evaluation import source_passages, claim_checks

OPENING = "ZenaTech reports contracted revenue backlog of more than C$20 million (approximately US$14 million)."
REPEATED = "Combined with more than C$20 million in contracted backlog, these awards give us greater visibility into future revenue."
OTHER = "Another company earned C$20 million in recognized revenue."


class FinancialInventoryTests(unittest.TestCase):
    def test_missing_repeated_figure_is_added_as_a_complete_grounded_assertion(self):
        text = OPENING + " " + REPEATED
        cached = [{"claim": OPENING, "where": "caption"}]
        merged = financial.complete_inventory(text, cached)
        self.assertEqual([item["claim"] for item in merged], [OPENING, REPEATED])
        self.assertEqual(cached, [{"claim": OPENING, "where": "caption"}])
        self.assertEqual(text[merged[1]["post_start"]:merged[1]["post_end"]], REPEATED)

    def test_equal_amounts_for_different_subjects_and_metrics_are_not_deduplicated(self):
        merged = financial.complete_inventory(OPENING + " " + OTHER, [{"claim": OPENING, "where": "caption"}])
        self.assertEqual([item["claim"] for item in merged], [OPENING, OTHER])

    def test_case_and_line_wrapping_do_not_duplicate_the_same_assertion(self):
        merged = financial.complete_inventory(OPENING, [{"claim": OPENING.lower().replace("contracted revenue", "contracted\nrevenue"), "where": "caption"}])
        self.assertEqual(len(merged), 1)

    def test_incomplete_extraction_remains_incomplete_after_financial_supplement(self):
        merged = financial.complete_inventory(OPENING, source_claim_inventory.ClaimBatch(complete=False))
        self.assertFalse(merged.complete)
        self.assertEqual(len(merged), 1)

    def test_same_text_in_caption_and_image_keeps_separate_locations(self):
        text = OPENING + "\nText in image 1:\n" + OPENING
        merged = financial.complete_inventory(text, [{"claim": OPENING, "where": "caption"}])
        self.assertEqual([item["where"] for item in merged], ["caption", "image"])


class FinancialCoveragePipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_omitted_quote_is_verified_against_existing_article_and_loses_deduction(self):
        for origin in ["newsroom", "source_links"]:
            with self.subTest(origin=origin):
                text = OPENING + " " + REPEATED
                check = SourceCheck(reference="Published announcement", url="https://www.zenatech.com/release/",
                    title="Contracted backlog announcement", kind="URL", where=origin, authority="COMPANY", status="READ")
                calls = []
                async def compare(post, label, title, url, published, body, *, inventory, failure_reasons=None):
                    calls.append(inventory)
                    return [sources._Result(**item, verdict="SUPPORTED", evidence="The published release states this.",
                        evidence_quotes=[item["claim"]], confidence=.95) for item in inventory], "test-model"
                with patch.object(source_claim_coverage, "identify", AsyncMock(return_value=[{"claim": OPENING, "where": "caption"}])), \
                     patch.object(sources.citation_finder, "find", return_value=[]), \
                     patch.object(newsroom_claim_sources, "readings", AsyncMock(return_value=[(check, ("release", text))])) as retrieve, \
                     patch.object(sources, "_read_link", AsyncMock()) as download, \
                     patch.object(source_passages, "EMBED_ENABLED", False), \
                     patch.object(sources, "_compare", compare):
                    result = await sources.run(text)
                download.assert_not_awaited()
                retrieve.assert_awaited_once()
                self.assertEqual(len(calls), 1)
                self.assertEqual({item["claim"] for item in calls[0]}, {OPENING, REPEATED})
                self.assertFalse(result.ai_failed)
                self.assertEqual(result.unbacked, [])
                findings = claim_checks.find_claims(text)
                financial.expand(findings, result.checks, text)
                sources.clear_supported(findings, result.checks)
                money = [item for item in findings if item.rule_number == "Rule 18"]
                self.assertEqual(len(money), 2)
                self.assertTrue(all(item.status == "CLEARED" and item.penalty == 0 for item in money))

    async def test_targeted_inventory_does_not_expand_into_unrequested_claims(self):
        assigned = [{"claim": "Payload is 50 kg.", "where": "caption"}]
        with patch.object(newsroom_claim_sources, "readings", AsyncMock(return_value=[])) as retrieve, \
             patch.object(sources.citation_finder, "find", return_value=[]):
            await sources.run(OPENING, claims=assigned)
        self.assertEqual(retrieve.call_args.args[0], assigned)

    async def test_unverified_second_occurrence_does_not_clear_from_the_same_amount_alone(self):
        text = OPENING + " " + OTHER
        check = SourceCheck(reference="Release", kind="URL", where="newsroom", status="READ", authority="COMPANY")
        async def compare(post, label, title, url, published, body, *, inventory, failure_reasons=None):
            return [sources._Result(**item, verdict="SUPPORTED" if item["claim"] == OPENING else "NOT_FOUND",
                evidence="The release verifies only the backlog.",
                evidence_quotes=[OPENING] if item["claim"] == OPENING else [], confidence=.95) for item in inventory], "test-model"
        with patch.object(source_claim_coverage, "identify", AsyncMock(return_value=[{"claim": OPENING, "where": "caption"}])), \
             patch.object(sources.citation_finder, "find", return_value=[]), \
             patch.object(newsroom_claim_sources, "readings", AsyncMock(return_value=[(check, ("release", OPENING))])), \
             patch.object(newsroom_claim_sources, "recall", AsyncMock(return_value=[])), \
             patch.object(sources.source_claim_recheck, "run", AsyncMock(return_value=(set(), set()))), \
             patch.object(source_passages, "EMBED_ENABLED", False), \
             patch.object(sources, "_compare", compare):
            result = await sources.run(text)
        findings = claim_checks.find_claims(text)
        financial.expand(findings, result.checks, text)
        sources.clear_supported(findings, result.checks)
        money = [item for item in findings if item.rule_number == "Rule 18"]
        self.assertEqual([item.passage for item in money if item.status == "CLEARED"], [OPENING])
        self.assertEqual([item.passage for item in money if item.status == "EVIDENCE_REQUIRED"], [OTHER])

    async def test_financial_seeds_cannot_mask_failed_general_extraction(self):
        with patch.object(source_claim_coverage, "identify", AsyncMock(return_value=None)), \
             patch.object(sources.citation_finder, "find", return_value=[]), \
             patch.object(newsroom_claim_sources, "readings", AsyncMock(return_value=[])), \
             patch.object(newsroom_claim_sources, "recall", AsyncMock(return_value=[])), \
             patch.object(sources.source_claim_recheck, "run", AsyncMock(return_value=(set(), set()))):
            result = await sources.run(OPENING)
        self.assertTrue(result.ai_failed)
        self.assertTrue(any(stage.stage == "CLAIM_EXTRACTION" for stage in result.incomplete_stages))
