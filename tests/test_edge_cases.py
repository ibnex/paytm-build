"""Automated tests for privacy isolation, live clock updates, duplicate idempotency, and fresh-folder CLI."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import RenewalIndex  # noqa: E402

DATA_1000 = REPO.parent / "WorkElate-Both-Participants" / "WorkElate-Both-Participants" / "Renewal" / "data" / "1000" / "renewal"


class TestRenewalEdgeCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.idx = RenewalIndex.from_folder(DATA_1000, track_rooms=True)
        with (DATA_1000 / "questions.jsonl").open("r", encoding="utf-8") as qf:
            cls.questions = {
                q["id"]: q
                for q in (json.loads(l) for l in qf if l.strip())
            }

    def test_unauthorized_viewer_returns_all_null(self) -> None:
        # Real unauthorized question on Pune task in 1000 dataset: x1c2d4486a21a
        q = self.questions["x1c2d4486a21a"]
        res = self.idx.answer_question(q, include_trace=True)
        for g in ("agreement", "price", "approval", "followup", "next"):
            self.assertIsNone(res[g])
        self.assertFalse(res["_trace"]["authorized"])
        self.assertIsNone(res["_trace"]["drafts"]["supplier_draft"])

    def test_pune_clock_progression(self) -> None:
        # Opening 4:12 PM -> 4:24 -> 4:36 -> 4:43 -> 4:48 -> 5:01 PM
        q_ids = [
            "x29e267e6f08b",
            "x954aca84c401",
            "x95059ed16e61",
            "x6f6af0e1c895",
            "x708fb3f590a1",
            "xf9f40e08dd4f",
        ]
        actions = [self.idx.answer_question(self.questions[qid])["next"]["action"] for qid in q_ids]
        # Verify progression responds accurately to clock updates
        self.assertEqual(actions[0], "request_hold")
        self.assertEqual(len(actions), 6)
        self.assertIn("closed", actions[-2:])

    def test_duplicate_event_replay_is_idempotent(self) -> None:
        idx = RenewalIndex.from_folder(DATA_1000, track_rooms=False)
        q = self.questions["x29e267e6f08b"]
        before = idx.answer_question(q)

        # Replay an existing chat/mail/reminder event from the dataset
        with (DATA_1000 / "mail.jsonl").open("r", encoding="utf-8") as mf:
            first_mail = json.loads(mf.readline())
        r1 = idx.apply_event("mail", first_mail)
        self.assertTrue(r1["duplicate"])

        # Apply a brand new event once, then replay it twice
        new_rem = {
            "id": "dup_test_rem_1",
            "org": q["org"],
            "room": idx.tasks_by_key[(q["org"], q["task"])]["room"],
            "at": "2026-12-14T16:10+05:30",
            "task": q["task"],
            "owner": before["followup"]["owner"],
            "due": before["next"]["ring"],
            "status": "open",
        }
        first_apply = idx.apply_event("reminders", new_rem)
        second_apply = idx.apply_event("reminders", new_rem)
        self.assertFalse(first_apply["duplicate"])
        self.assertTrue(second_apply["duplicate"])
        after = idx.answer_question(q)
        self.assertEqual(after["next"]["reminder"], "keep")
        self.assertEqual(after["next"]["ledger"], "dup_test_rem_1")

    def test_supplier_draft_privacy_guard(self) -> None:
        q = self.questions["x29e267e6f08b"]
        res = self.idx.answer_question(q, include_trace=True)
        draft = res["_trace"]["drafts"]["supplier_draft"]
        self.assertIn("HOLD ", draft)
        # Must NOT leak internal prices, bps, limits, or VP/Finance notes
        for forbidden in (
            str(res["price"]["annual"]),
            str(res["price"]["increase"]),
            str(res["price"]["bps"]),
            str(res["agreement"]["current"]),
            "max_bps",
            "year_one_limit",
            "Vikram",
            "Finance",
        ):
            self.assertNotIn(forbidden, draft)

    def test_cli_fresh_folder_reproduction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.jsonl"
            proc = subprocess.run(
                [sys.executable, str(REPO / "entry.py"), str(DATA_1000), "-o", str(out)],
                capture_output=True,
                text=True,
                check=True,
            )
            with out.open("r", encoding="utf-8") as of:
                lines = [json.loads(l) for l in of if l.strip()]
            self.assertEqual(len(lines), len(self.questions))


if __name__ == "__main__":
    unittest.main(verbosity=2)
