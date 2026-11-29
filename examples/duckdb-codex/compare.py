"""Audit an actual DuckDB report refactor with native Codex replies."""
import argparse
import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

from codex_cli import codex_request, differences, response_schema
import team_run


SOURCE = "https://raw.githubusercontent.com/allisonhorst/palmerpenguins/8957207b78d6ccd1b4654a9dd9c9041b657478ab/inst/extdata/penguins.csv"
SOURCE_SHA256 = "f204db2c753b0937caac3cb35258562c14f073e4bbc76be24b4c51ce22767a93"
VERSION = "1.2.2"
REFERENCE = "sex IS DISTINCT FROM 'male'"
CANDIDATE = "sex <> 'male'"
REPAIR = "(sex <> 'male' OR sex IS NULL)"
FIELDS = ["island", "year", "sex", "body_mass_g"]
RANK_FIELDS = ["island", "year", "species", "sex", "body_mass_g"]
RANK_WINDOW = "OVER (PARTITION BY island, year, species ORDER BY body_mass_g DESC)"
CASES = ("null-filter", "rank-ties", "sampling-order")


def source_bytes(path):
    if path is None:
        with urlopen(SOURCE, timeout=25) as stream:
            raw = stream.read(100_001)
    else:
        raw = path.read_bytes()
    if sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("The CSV does not match the pinned Palmer Penguins data.")
    return raw


def measure(raw, case="null-filter"):
    import duckdb

    if duckdb.__version__ != VERSION:
        raise ValueError(f"Use DuckDB {VERSION}, found {duckdb.__version__}")
    if sha256(raw).hexdigest() != SOURCE_SHA256:
        raise ValueError("Unexpected CSV fingerprint.")

    with TemporaryDirectory() as directory, duckdb.connect(":memory:") as db:
        source = Path(directory)/"penguins.csv"
        source.write_bytes(raw)
        db.execute("""
            CREATE TABLE penguins AS
            SELECT ROW_NUMBER() OVER () AS row_id, island, CAST(year AS INTEGER) AS year,
                   species, sex, CAST(body_mass_g AS BIGINT) AS body_mass_g
            FROM read_csv(?, header=true, nullstr='NA')
        """, [str(source)])
        db.execute("SET threads = 1")
        if case == "sampling-order":
            ref = """
                SELECT * FROM (
                    SELECT * FROM penguins WHERE body_mass_g IS NOT NULL
                    AND sex IS DISTINCT FROM 'male' ORDER BY row_id
                ) USING SAMPLE reservoir(50 ROWS) REPEATABLE (42)
            """
            cand = """
                SELECT * FROM (
                    SELECT * FROM (
                        SELECT * FROM penguins WHERE body_mass_g IS NOT NULL ORDER BY row_id
                    ) USING SAMPLE reservoir(50 ROWS) REPEATABLE (42)
                ) WHERE sex IS DISTINCT FROM 'male'
            """
            predicates = (" ".join(ref.split()), " ".join(cand.split()), " ".join(ref.split()))
            selections = predicates
        elif case == "rank-ties":
            reference = f"RANK() {RANK_WINDOW} <= 3"
            predicates = (reference, f"ROW_NUMBER() {RANK_WINDOW} <= 3", reference)
            selection = "QUALIFY"
        else:
            predicates = (REFERENCE, CANDIDATE, REPAIR)
            selection = "AND"
        if case != "sampling-order":
            selections = [f"SELECT island, year, body_mass_g FROM penguins WHERE body_mass_g IS NOT NULL "
                          f"{selection} ({predicate})" for predicate in predicates]
        for name, select in zip(("reference", "candidate", "repair"), selections):
            db.execute(f"""
                CREATE VIEW {name} AS
                WITH selected AS ({select})
                SELECT island, year, COUNT(*) AS n, SUM(body_mass_g) AS grams
                FROM selected GROUP BY island, year
            """)
        source_rows, null_sex = db.execute("SELECT COUNT(*), COUNT(*)-COUNT(sex) FROM penguins").fetchone()
        ref_rows, ref_grams = db.execute("SELECT SUM(n), SUM(grams) FROM reference").fetchone()
        cand_rows, cand_grams = db.execute("SELECT SUM(n), SUM(grams) FROM candidate").fetchone()
        changes = db.execute("""
            SELECT COALESCE(r.island,c.island) AS island, COALESCE(r.year,c.year) AS year,
                   COALESCE(r.n,0)-COALESCE(c.n,0) AS lost_rows,
                   COALESCE(r.grams,0)-COALESCE(c.grams,0) AS lost_grams
            FROM reference r FULL JOIN candidate c USING (island,year)
            WHERE r.n IS DISTINCT FROM c.n OR r.grams IS DISTINCT FROM c.grams
            ORDER BY island,year
        """).fetchall()
        repair_diff, = db.execute("""
            SELECT COUNT(*) FROM (
                (SELECT * FROM reference EXCEPT ALL SELECT * FROM repair)
                UNION ALL
                (SELECT * FROM repair EXCEPT ALL SELECT * FROM reference)
            )
        """).fetchone()

    projection = io.StringIO()
    columns = RANK_FIELDS if case == "rank-ties" else FIELDS
    writer = csv.DictWriter(projection, columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    writer.writerows(csv.DictReader(io.StringIO(raw.decode("utf-8"))))
    observed = {
        "source_rows": source_rows, "source_null_sex": null_sex,
        "reference_rows": ref_rows, "candidate_rows": cand_rows,
        "reference_grams": ref_grams, "candidate_grams": cand_grams,
        "lost_rows": ref_rows-cand_rows, "lost_grams": ref_grams-cand_grams,
        "changed_groups": len(changes), "max_group_rows_lost": max((row[2] for row in changes), default=0),
        "approve_candidate": not changes, "approve_repair": repair_diff == 0,
    }
    return {
        "source": SOURCE, "sha256": SOURCE_SHA256, "duckdb": VERSION,
        **({"case":case} if case != "null-filter" else {}),
        "changed_groups": changes,
        "journal": [{
            "id": "report", "passed": True, "observed": observed,
            "inputs": {"rows_csv":projection.getvalue(), "reference":predicates[0],
                       "candidate":predicates[1], "repair":predicates[2]},
        }],
    }


def profile_for(case):
    if case == "sampling-order":
        return "duckdb-sampling-report"
    return "duckdb-ranked-report" if case == "rank-ties" else "duckdb-report"


def review(journal, baseline, ask_workbench, model, case="null-filter"):
    plan = team_run.dispatch(profile_for(case))
    expected = journal[0]["observed"]
    shape_ok, wrong = differences(baseline, expected)
    if expected["approve_candidate"]:
        raise ValueError("The trial did not reproduce the report regression.")

    with TemporaryDirectory() as folder:
        path = Path(folder)/"observations.json"

        def execute(rows, complete):
            path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            return team_run.execute(plan, complete, model, journal=path)

        def complete(kind, packet, schema, instructions):
            assert kind == "draft" and schema == response_schema(expected)
            return ask_workbench(packet.get("recheck"))

        audit = execute(journal, complete)
        final = audit["stages"][0].get("result", {}).get("facts")

        def unexpected(*args):
            raise AssertionError("The failed SQL contract must stop before a model call.")

        rejected = execute([{**journal[0], "passed": expected["approve_candidate"]}], unexpected)
        restored = None
        if final is not None:
            result = execute([{**journal[0], "passed": expected["approve_repair"]}],
                             lambda *args: {"facts":final})
            restored = {"status":result["status"], "gate":result["gate"]}
    return {
        "model": model,
        "without_workbench": {"response":baseline, "schema_accepts":shape_ok, "mismatches":wrong},
        "with_workbench": audit,
        "release_gates": {
            "candidate": {"status":rejected["status"], "gate":rejected["gate"], "agent_calls":len(rejected["stages"])},
            "repair": restored,
        },
    }


def run_codex(measurement, model, effort="medium"):
    journal = measurement["journal"]
    case = measurement.get("case", "null-filter")
    schema = response_schema(journal[0]["observed"])
    data = json.dumps(journal[0]["inputs"], ensure_ascii=False, separators=(",", ":"))
    task = (ROOT/f"prompts/{profile_for(case)}/review.md").read_text(encoding="utf-8")
    first, receipt = codex_request(task, data, schema, model, effort=effort)
    receipts = [{"mode":"standalone", **receipt}]

    def ask(notes):
        response, recorded = codex_request(task, data, schema, model, notes, effort)
        receipts.append({"mode":"workbench-first" if notes is None else "workbench-recheck", **recorded})
        return response

    report = review(journal, first, ask, model, case)
    report["reasoning_effort"] = effort
    report["codex_turns"] = receipts
    return report


def write(path, payload):
    with path.open("x", encoding="utf-8", newline="\n") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
        output.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Pinned local CSV. Download the official file if omitted.")
    parser.add_argument("--case", choices=CASES, default="null-filter")
    parser.add_argument("--measurements", type=Path, required=True)
    parser.add_argument("--report", type=Path, help="Run native Codex and save the comparison.")
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--effort", choices=("low", "medium"), default="medium")
    args = parser.parse_args()
    measurement = measure(source_bytes(args.csv), args.case)
    write(args.measurements, measurement)
    if args.report:
        write(args.report, run_codex(measurement, args.model, args.effort))


if __name__ == "__main__":
    main()
