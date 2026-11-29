import json
import os
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT/"examples/typer-codex"
sys.path.insert(0, str(EXAMPLE))

import compare
import probe


class TyperCompatibilityTest(unittest.TestCase):
    def setUp(self):
        self.measurement = json.loads((EXAMPLE/"probe-results.json").read_text(encoding="utf-8"))
        self.journal = compare.make_journal(self.measurement)
        self.expected = self.journal[0]["observed"]

    def test_upstream_runtime_matrix_and_known_regressions(self):
        external = os.environ.get("WORKBENCH_TYPER_PROBE")
        measurement = (json.loads(Path(external).read_text(encoding="utf-8"))
                       if external else self.measurement)
        self.assertEqual(measurement["source"]["sha256"], probe.SOURCE_SHA256)
        facts = compare.make_journal(measurement)[0]["observed"]
        self.assertEqual([facts[key] for key in ("baseline_passed", "click_upgrade_passed", "typer_upgrade_passed")],
                         [21, 9, 21])
        self.assertEqual(facts["click_type_errors"], 12)
        self.assertEqual(facts["lost_help_commands"], 5)
        self.assertEqual(facts["lost_input_errors"], 7)

    def test_valid_json_with_wrong_real_count_is_rechecked(self):
        wrong = {"facts": {**self.expected, "click_type_errors": 11}}
        correct = {"facts": self.expected}
        messages = []

        def agent(notes):
            messages.append(notes)
            return wrong if notes is None else correct

        result = compare.orchestrate(self.journal, wrong, agent, "controlled")
        self.assertTrue(result["standalone_codex"]["schema_accepts"])
        self.assertEqual(result["standalone_codex"]["mismatches"]["click_type_errors"],
                         {"reported": 11, "measured": 12})
        self.assertIsNone(messages[0])
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[1][0]["expected"], 12)
        self.assertEqual(result["workbench_audit"]["status"], "ready_for_review")
        self.assertEqual(result["release_gates"]["click_only"],
                         {"status": "blocked", "gate": "fail", "model_calls": 0})
        self.assertEqual(result["release_gates"]["typer_fix"]["status"], "ready_for_review")

    def test_published_codex_responses_replay_against_measured_journal(self):
        actual = json.loads((EXAMPLE/"codex-comparison.json").read_text(encoding="utf-8"))
        self.assertEqual(self.journal, actual["workbench_audit"]["checks"])
        turns = actual["codex_turns"]
        self.assertEqual(turns[0]["mode"], "standalone")
        self.assertEqual(turns[1]["mode"], "workbench-first")
        self.assertEqual(turns[0]["request_sha256"], turns[1]["request_sha256"])
        captured = actual["workbench_audit"]["stages"][0]["attempts"]
        replies = iter(item["response"] for item in captured)
        rerun = compare.orchestrate(
            self.journal, actual["standalone_codex"]["response"], lambda notes: next(replies), actual["model"]
        )
        self.assertEqual(rerun["standalone_codex"], actual["standalone_codex"])
        self.assertEqual(rerun["workbench_audit"]["stages"][0]["attempts"], captured)
        self.assertEqual(rerun["release_gates"], actual["release_gates"])


if __name__ == "__main__":
    unittest.main()
