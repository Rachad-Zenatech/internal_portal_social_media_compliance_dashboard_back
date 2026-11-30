"""Offline regressions for feedback queue SQL and its public API contract."""
from pathlib import Path
import sqlite3
import sys
from typing import get_args
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from models.compliance.submission_model import QueueTab, ReviewQueueCounts
from services.compliance.submissions.feedback_queue import QUEUE_TAB_STATUSES, _QUEUE_ORDER, _queue_filter


class FeedbackQueueTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE posts (id text, status text, publish_after_changes boolean, deleted_at text)")
        self.db.executemany("INSERT INTO posts VALUES (?, ?, ?, ?)", [
            ("draft", "DRAFT", False, None),
            ("waiting", "IN_REVIEW", False, None),
            ("legacy_waiting", "IN_REVIEW", True, None),
            ("returned", "CHANGES_REQUESTED", False, None),
            ("legacy_final_edits", "CHANGES_REQUESTED", True, None),
            ("finished", "APPROVED", False, None),
            ("legacy_rejected", "REJECTED", False, None),
            ("deleted", "APPROVED", False, "2026-11-01"),
        ])

    def ids(self, tab):
        return {row[0] for row in self.db.execute(
            f"SELECT s.id FROM posts s WHERE {_queue_filter(tab)} AND s.deleted_at IS NULL")}

    def test_awaiting_feedback_tracks_actual_review_handoff(self):
        self.assertEqual(self.ids("awaiting_feedback"), {"waiting", "legacy_waiting"})

    def test_completed_feedback_includes_both_legacy_outcomes(self):
        self.assertEqual(self.ids("feedback_complete"), {
            "returned", "legacy_final_edits", "finished", "legacy_rejected"})

    def test_queues_are_disjoint_and_counts_match_their_rows(self):
        self.assertFalse(self.ids("awaiting_feedback") & self.ids("feedback_complete"))
        for tab in ("awaiting_feedback", "feedback_complete"):
            count = self.db.execute(f"SELECT count(*) FROM posts s WHERE {_queue_filter(tab)} AND s.deleted_at IS NULL").fetchone()[0]
            self.assertEqual(count, len(self.ids(tab)))

    def test_public_contract_supports_new_and_legacy_clients(self):
        self.assertEqual(set(get_args(QueueTab)), set(QUEUE_TAB_STATUSES))
        self.assertEqual(set(QUEUE_TAB_STATUSES), set(_QUEUE_ORDER))
        counts = ReviewQueueCounts(awaiting_feedback=2, feedback_complete=4, review=1)
        self.assertEqual(counts.awaiting_feedback, 2)
        self.assertEqual(counts.feedback_complete, 4)
        self.assertEqual(counts.review, 1)

    def test_completed_feedback_has_no_legacy_thirty_day_cutoff(self):
        self.assertNotIn("INTERVAL", _queue_filter("feedback_complete"))
        self.assertIn("INTERVAL", _queue_filter("done"))


if __name__ == "__main__":
    unittest.main()
