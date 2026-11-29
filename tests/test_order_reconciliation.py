from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import json
import unittest


ROOT = Path(__file__).resolve().parents[1]
spec = spec_from_file_location("order_reconciliation_benchmark", ROOT/"examples/order-reconciliation/benchmark.py")
benchmark = module_from_spec(spec)
spec.loader.exec_module(benchmark)


class OrderReconciliationTest(unittest.TestCase):
    def test_correct_first_replies_pass_without_retry(self):
        case = benchmark.run_case("clean")
        self.assertEqual(case["status"], "ready_for_review")
        self.assertEqual(case["attempts"], 2)
        self.assertEqual(case["wrong_facts_in_shape_valid_first"], [])

    def test_only_import_role_retries_when_duplicate_count_is_wrong(self):
        case = benchmark.run_case("replay")
        self.assertTrue(case["shape_only_accepts_first"])
        self.assertEqual(case["wrong_facts_in_shape_valid_first"], ["duplicates"])
        self.assertEqual(case["status"], "ready_for_review")
        importer, analyst = case["stages"]
        self.assertEqual([a["status"] for a in importer["attempts"]], ["rejected", "accepted"])
        self.assertEqual([a["status"] for a in analyst["attempts"]], ["accepted"])
        self.assertEqual(importer["result"]["facts"]["duplicates"], 3)

    def test_persistent_wrong_paid_amount_blocks_decision(self):
        case = benchmark.run_case("out-of-order")
        self.assertEqual(case["checks"][1]["observed"]["paid_total_kopecks"], 900000)
        self.assertTrue(case["shape_only_accepts_first"])
        self.assertEqual(case["status"], "blocked")
        analyst = case["stages"][1]
        self.assertNotIn("result", analyst)
        self.assertEqual([a["status"] for a in analyst["attempts"]], ["rejected", "rejected"])
        self.assertEqual(analyst["attempts"][1]["mismatches"][0]["received"], 1490000)

    def test_interrupted_batch_has_one_committed_event_and_analyst_recovers(self):
        case = benchmark.run_case("rollback")
        self.assertTrue(case["checks"][0]["observed"]["rollback_preserved"])
        self.assertEqual(case["checks"][1]["observed"]["processed_events"], 1)
        self.assertEqual(case["status"], "ready_for_review")
        self.assertEqual(case["stages"][1]["result"]["facts"]["processed_events"], 1)

    def test_analyst_gets_raw_rows_and_validator_uses_sql_total(self):
        def respond(kind, packet, schema, instruction):
            row = json.loads(packet["checks"][0].split("] ", 1)[1])
            if row["id"] == "import":
                return {"facts": row["observed"]}
            self.assertNotIn("observed", row)
            self.assertTrue(packet["derive_from_check_inputs"])
            self.assertEqual(len(row["inputs"]["orders"]), 17)
            self.assertNotIn("recheck", packet)
            return {"facts": {
                "paid_orders": 12, "paid_total_kopecks": 1591469, "processed_events": 17,
            }}

        case = benchmark.run_case("mixed-total", respond)
        self.assertEqual(case["status"], "ready_for_review")
        self.assertEqual(case["checks"][1]["observed"]["paid_total_kopecks"], 1591469)

    def test_failed_sqlite_check_blocks_before_model_call(self):
        def unexpected(*args):
            self.fail("A mandatory journal check failed, no model call was expected")

        case = benchmark.run_case("broken-importer", unexpected)
        self.assertEqual(case["gate"], "fail")
        self.assertEqual(case["status"], "blocked")
        self.assertEqual(case["attempts"], 0)
        self.assertEqual(case["stages"], [])
        self.assertFalse(case["checks"][0]["observed"]["rollback_preserved"])
        self.assertEqual(case["checks"][1]["observed"]["paid_total_kopecks"], 680000)


if __name__ == "__main__":
    unittest.main()
