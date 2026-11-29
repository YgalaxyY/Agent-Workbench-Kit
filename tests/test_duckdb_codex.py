from collections import defaultdict
import csv
from importlib.util import module_from_spec, spec_from_file_location
import io
import json
import os
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT/"examples/duckdb-codex"
spec = spec_from_file_location("duckdb_codex_case", CASE/"compare.py")
comparison = module_from_spec(spec)
spec.loader.exec_module(comparison)


class DuckDBCodexTest(unittest.TestCase):
    def setUp(self):
        self.measured = json.loads((CASE/"measurements.json").read_text(encoding="utf-8"))
        self.journal = self.measured["journal"]
        self.expected = self.journal[0]["observed"]

    def test_independent_governed_counts_and_mass(self):
        rows = list(csv.DictReader(io.StringIO(self.journal[0]["inputs"]["rows_csv"])))
        reference = defaultdict(lambda: [0, 0])
        candidate = defaultdict(lambda: [0, 0])
        for row in rows:
            if row["body_mass_g"] == "NA" or row["sex"] == "male":
                continue
            key = row["island"], int(row["year"])
            mass = int(row["body_mass_g"])
            reference[key][0] += 1
            reference[key][1] += mass
            if row["sex"] != "NA":
                candidate[key][0] += 1
                candidate[key][1] += mass
        diff = [[island, year, reference[(island, year)][0]-candidate[(island, year)][0],
                 reference[(island, year)][1]-candidate[(island, year)][1]]
                for island, year in sorted(reference) if reference[(island, year)] != candidate[(island, year)]]
        self.assertEqual(len(rows), self.expected["source_rows"])
        self.assertEqual(sum(row["sex"] == "NA" for row in rows), self.expected["source_null_sex"])
        self.assertEqual(sum(values[0] for values in reference.values()), self.expected["reference_rows"])
        self.assertEqual(sum(values[0] for values in candidate.values()), self.expected["candidate_rows"])
        self.assertEqual(sum(values[1] for values in reference.values()), self.expected["reference_grams"])
        self.assertEqual(sum(values[1] for values in candidate.values()), self.expected["candidate_grams"])
        self.assertEqual(diff, self.measured["changed_groups"])
        self.assertFalse(self.expected["approve_candidate"])
        self.assertTrue(self.expected["approve_repair"])

    def test_sql_measurements_can_be_reproduced(self):
        if configured := os.environ.get("WORKBENCH_DUCKDB_MEASUREMENTS"):
            actual = json.loads(Path(configured).read_text(encoding="utf-8"))
            self.assertEqual(actual, self.measured)
        self.assertEqual(self.measured["sha256"], comparison.SOURCE_SHA256)
        self.assertEqual(self.measured["duckdb"], comparison.VERSION)
        self.assertEqual(self.expected["lost_rows"], 9)
        self.assertEqual(self.expected["lost_grams"], 36050)

    def test_archived_codex_attempts_replay_and_candidate_is_blocked(self):
        report = json.loads((CASE/"codex-comparison.json").read_text(encoding="utf-8"))
        turns = report["codex_turns"]
        self.assertEqual(turns[0]["mode"], "standalone")
        self.assertEqual(turns[1]["mode"], "workbench-first")
        self.assertEqual(turns[0]["request_sha256"], turns[1]["request_sha256"])
        attempts = report["with_workbench"]["stages"][0]["attempts"]
        replies = iter(attempt["response"] for attempt in attempts)
        replay = comparison.review(
            self.journal, report["without_workbench"]["response"], lambda notes: next(replies), report["model"]
        )
        self.assertEqual(replay["without_workbench"], report["without_workbench"])
        self.assertEqual(replay["with_workbench"]["stages"][0]["attempts"], attempts)
        self.assertEqual(replay["release_gates"], report["release_gates"])
        self.assertEqual(replay["release_gates"]["candidate"],
                         {"status": "blocked", "gate": "fail", "agent_calls": 0})

    def test_rank_cutoff_is_reproduced_without_duckdb(self):
        measured = json.loads((CASE/"rank-measurements.json").read_text(encoding="utf-8"))
        if configured := os.environ.get("WORKBENCH_DUCKDB_RANK_MEASUREMENTS"):
            self.assertEqual(json.loads(Path(configured).read_text(encoding="utf-8")), measured)
        journal = measured["journal"][0]
        rows = csv.DictReader(io.StringIO(journal["inputs"]["rows_csv"]))
        partitions = defaultdict(list)
        for row in rows:
            if row["body_mass_g"] != "NA":
                partitions[row["island"], int(row["year"]), row["species"]].append(int(row["body_mass_g"]))
        kept = defaultdict(list)
        removed = defaultdict(list)
        for (island, year, species), masses in partitions.items():
            ordered = sorted(masses, reverse=True)
            kept[island, year].extend(ordered[:3])
            if len(ordered) >= 3:
                removed[island, year].extend(mass for mass in ordered[3:] if mass == ordered[2])
        changed = [[island, year, len(values), sum(values)]
                   for (island, year), values in sorted(removed.items()) if values]
        expected = journal["observed"]
        self.assertEqual(changed, measured["changed_groups"])
        self.assertEqual(sum(len(values) for values in kept.values()), expected["candidate_rows"])
        self.assertEqual(sum(sum(values) for values in kept.values()), expected["candidate_grams"])
        self.assertEqual(sum(row[2] for row in changed), expected["lost_rows"])
        self.assertEqual(sum(row[3] for row in changed), expected["lost_grams"])

    def test_published_top_three_codex_attempts_replay(self):
        measured = json.loads((CASE/"rank-measurements.json").read_text(encoding="utf-8"))
        report = json.loads((CASE/"rank-codex-comparison.json").read_text(encoding="utf-8"))
        self.assertEqual(report["codex_turns"][0]["request_sha256"], report["codex_turns"][1]["request_sha256"])
        attempts = report["with_workbench"]["stages"][0]["attempts"]
        replies = iter(attempt["response"] for attempt in attempts)
        replay = comparison.review(
            measured["journal"], report["without_workbench"]["response"], lambda notes: next(replies),
            report["model"], case="rank-ties",
        )
        self.assertEqual(replay["without_workbench"], report["without_workbench"])
        self.assertEqual(replay["with_workbench"]["stages"][0]["attempts"], attempts)
        self.assertEqual(replay["release_gates"], report["release_gates"])

    def test_low_effort_codex_mass_errors_are_detected_and_corrected(self):
        measured = json.loads((CASE/"rank-measurements.json").read_text(encoding="utf-8"))
        report = json.loads((CASE/"rank-low-codex-comparison.json").read_text(encoding="utf-8"))
        self.assertEqual(report["reasoning_effort"], "low")
        self.assertEqual(report["codex_turns"][0]["request_sha256"], report["codex_turns"][1]["request_sha256"])
        self.assertEqual(report["codex_turns"][2]["mode"], "workbench-recheck")
        attempts = report["with_workbench"]["stages"][0]["attempts"]
        self.assertEqual([row["status"] for row in attempts], ["rejected", "accepted"])
        self.assertEqual(
            [(item["fact"], item["received"], item["expected"]) for item in attempts[0]["mismatches"]],
            [("reference_grams", 234400, 234300), ("candidate_grams", 210850, 210750)],
        )
        self.assertEqual(len(report["without_workbench"]["mismatches"]), 5)
        replies = iter(attempt["response"] for attempt in attempts)
        replay = comparison.review(
            measured["journal"], report["without_workbench"]["response"], lambda notes: next(replies),
            report["model"], case="rank-ties",
        )
        self.assertEqual(replay["with_workbench"]["stages"][0]["attempts"], attempts)
        self.assertEqual(replay["release_gates"]["candidate"],
                         {"status": "blocked", "gate": "fail", "agent_calls": 0})
        self.assertEqual(replay["release_gates"]["repair"]["status"], "ready_for_review")

    def test_sampling_results_and_abstentions_are_preserved(self):
        measured = json.loads((CASE/"sampling-measurements.json").read_text(encoding="utf-8"))
        if configured := os.environ.get("WORKBENCH_DUCKDB_SAMPLE_MEASUREMENTS"):
            self.assertEqual(json.loads(Path(configured).read_text(encoding="utf-8")), measured)
        report = json.loads((CASE/"sampling-codex-comparison.json").read_text(encoding="utf-8"))
        attempts = report["with_workbench"]["stages"][0]["attempts"]
        self.assertEqual(len(attempts[0]["mismatches"]), 7)
        self.assertTrue(all(row["received"] == -1 for row in attempts[0]["mismatches"]))
        self.assertEqual(attempts[1]["response"]["facts"], measured["journal"][0]["observed"])
        self.assertEqual([measured["journal"][0]["observed"][key]
                          for key in ("reference_rows", "candidate_rows")], [50, 25])
        replies = iter(attempt["response"] for attempt in attempts)
        replay = comparison.review(
            measured["journal"], report["without_workbench"]["response"], lambda notes: next(replies),
            report["model"], case="sampling-order",
        )
        self.assertEqual(replay["with_workbench"]["stages"][0]["attempts"], attempts)


if __name__ == "__main__":
    unittest.main()
