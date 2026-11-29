from pathlib import Path
import json
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import team_run
import workbench


class TeamJournalTest(unittest.TestCase):
    def setUp(self):
        self.plan = team_run.dispatch("ticket-review")

    def accept(self, packet):
        self.assertEqual([entry["facts"] for entry in packet["specialist_reports"]],
                         [{"active_bookings": 1}, {"issued_tickets": 1}])
        self.assertNotIn("recheck", packet)
        return {"verdict": "accept", "reason": "Проверено.", "items": [
            {"claim": "Одна выдача.", "source_ref": "S1:4", "check_ref": "T1:2"},
        ]}

    def test_only_rejected_specialist_gets_another_attempt(self):
        def response(kind, packet, schema, prompt):
            if kind == "review":
                return self.accept(packet)
            assigned = packet["journal_fields"]
            if "active_bookings" in assigned:
                self.assertNotIn("recheck", packet)
                return {"facts": {"active_bookings": 1}}
            self.assertEqual(assigned, {"issued_tickets": {"check_ref": "T1:2", "field": "issued_tickets"}})
            if "recheck" not in packet:
                return {"facts": {"issued_tickets": 5}}
            self.assertEqual(packet["recheck"], [
                {"fact": "issued_tickets", "received": 5, "missing": False,
                 "check_ref": "T1:2", "field": "issued_tickets", "expected": 1},
            ])
            return {"facts": {"issued_tickets": 1}}

        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["status"], "ready_for_review")
        booking, qa, lead = report["stages"]
        self.assertEqual([attempt["status"] for attempt in booking["attempts"]], ["accepted"])
        self.assertEqual([attempt["status"] for attempt in qa["attempts"]], ["rejected", "accepted"])
        self.assertEqual(qa["attempts"][0]["response"]["facts"]["issued_tickets"], 5)
        self.assertEqual(qa["result"]["facts"], {"issued_tickets": 1})
        self.assertEqual(lead["result"]["verdict"], "accept")

    def test_second_mismatch_blocks_review_and_retains_both_attempts(self):
        def response(kind, packet, schema, prompt):
            self.assertEqual(kind, "draft")
            if "active_bookings" in packet["journal_fields"]:
                return {"facts": {"active_bookings": 1}}
            return {"facts": {"issued_tickets": True if "recheck" not in packet else 5}}

        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["gate"], "pass")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([stage["id"] for stage in report["stages"]], ["booking", "qa"])
        qa = report["stages"][1]
        self.assertNotIn("result", qa)
        self.assertEqual([attempt["status"] for attempt in qa["attempts"]], ["rejected", "rejected"])
        self.assertIs(qa["attempts"][0]["mismatches"][0]["received"], True)

    def test_missing_assigned_field_in_journal_blocks_role_before_call(self):
        self.plan["specialists"][1]["facts"]["issued_tickets"]["check"] = "parallel"
        def response(kind, packet, schema, prompt):
            self.assertEqual(kind, "draft")
            self.assertEqual(list(packet["journal_fields"]), ["active_bookings"])
            return {"facts": {"active_bookings": 1}}

        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["status"], "blocked")
        self.assertIn("скалярного поля", report["stages"][1]["error"])

    def test_explicit_journal_controls_expected_value(self):
        old = (ROOT / self.plan["journal"]).read_text(encoding="utf-8")
        rows = json.loads(old)
        rows[1]["observed"]["issued_tickets"] = 3
        with TemporaryDirectory() as temp:
            path = Path(temp) / "alternate.json"
            path.write_text(json.dumps(rows), encoding="utf-8")

            def response(kind, packet, schema, prompt):
                if kind == "review":
                    self.assertEqual(packet["specialist_reports"][1]["facts"]["issued_tickets"], 3)
                    return {"verdict": "accept", "reason": "Проверено.", "items": [
                        {"claim": "Сверено.", "source_ref": "S1:4", "check_ref": "T1:2"},
                    ]}
                if "active_bookings" in packet["journal_fields"]:
                    return {"facts": {"active_bookings": 1}}
                self.assertIn('"issued_tickets": 3', packet["checks"][0])
                return {"facts": {"issued_tickets": 3}}

            report = team_run.execute(self.plan, response, "test", journal=path)
        self.assertEqual(report["status"], "ready_for_review")
        self.assertEqual(report["evidence"]["T1:2"]["path"], "alternate.json")


if __name__ == "__main__":
    unittest.main()
