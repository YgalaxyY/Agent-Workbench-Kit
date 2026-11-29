from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import catalog_release_checks
import team_run


def findings(source, check):
    return {"summary": "Проверено.", "items": [
        {"claim": "Наблюдение прогона.", "source_ref": source, "check_ref": check}
    ]}


def grounded(packet):
    return findings(packet["source"][0].split()[0], packet["checks"][0].split()[0])


class CatalogReleaseChecksTest(unittest.TestCase):
    def test_release_scenarios_use_production_catalog_logic(self):
        report = {row["id"]: row for row in catalog_release_checks.checks()}
        self.assertEqual(set(report), {"new-route", "timeout", "dangling-reference",
                                       "missing-required-route", "unknown-schema"})
        self.assertTrue(all(item["passed"] for item in report.values()))
        self.assertEqual(report["new-route"]["observed"]["topics"], ["code"])
        for name, check in report.items():
            if name != "new-route":
                self.assertTrue(check["observed"]["cache_preserved"], name)


class TeamRunTest(unittest.TestCase):
    def setUp(self):
        self.plan = team_run.dispatch("catalog-release")

    def test_specialists_get_distinct_prompts_skills_and_sources(self):
        rendezvous = threading.Barrier(3, timeout=3)
        def response(kind, packet, schema, instruction):
            if kind == "review":
                self.assertEqual(len(packet["specialist_reports"]), 3)
                return {"verdict": "accept", "reason": "Сверено.", "items": findings("S1:1","T1:1")["items"]}
            rendezvous.wait()
            identity = instruction.splitlines()[0]
            if "API" in identity:
                self.assertIn("project", "\n".join(packet["source"]))
                self.assertNotIn("baseline_failures", packet)
                self.assertTrue(packet["procedure"].startswith("---"))
                return grounded(packet)
            if "надёжности" in identity:
                self.assertIn("choose_snapshot", "\n".join(packet["source"]))
                self.assertNotIn("T1:1", "\n".join(packet["checks"]))
                return grounded(packet)
            self.assertIn("T0:1", packet["baseline_failures"][0])
            return grounded(packet)

        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["status"], "ready_for_review")
        self.assertEqual([row["id"] for row in report["stages"]], ["contract", "reliability", "qa", "release"])
        self.assertEqual(len({row["prompt_sha256"] for row in report["stages"]}), 4)
        self.assertEqual(len({row["skill"] for row in report["stages"]}), 4)

    def test_model_acceptance_cannot_override_failed_gate(self):
        def response(kind, packet, schema, instruction):
            if kind == "review":
                return {"verdict": "accept", "reason": "Сверено.", "items": findings("S1:1","T1:1")["items"]}
            return grounded(packet)
        with patch.dict(team_run.CHECKS, {
            "catalog-release": lambda: [dict(id=key, passed=key != "new-route", observed={})
                                       for key in ("new-route", "timeout", "dangling-reference",
                                                   "missing-required-route", "unknown-schema")],
        }):
            report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["gate"], "fail")
        self.assertEqual(report["stages"][-1]["result"]["verdict"], "accept")
        self.assertEqual(report["status"], "blocked")

    def test_specialist_cannot_cite_unassigned_observation(self):
        def response(kind, packet, schema, instruction):
            if "надёжности" in instruction.splitlines()[0]:
                return findings(packet["source"][0].split()[0], "T1:1")
            return grounded(packet)
        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["stages"][1]["status"], "blocked")
        self.assertNotIn("release", {stage["id"] for stage in report["stages"]})

    def test_brief_only_is_not_a_review(self):
        def response(kind, packet, schema, instruction):
            return findings("S1:1","S1:1")
        report = team_run.execute(self.plan, response, "test")
        self.assertEqual(report["gate"], "pass")
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(all(stage["status"] == "blocked" for stage in report["stages"]))


if __name__ == "__main__":
    unittest.main()
