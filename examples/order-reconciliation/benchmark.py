"""Exercise the actual Workbench coordinator against independently measured SQLite state."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import team_run
import workbench


CASES = ("clean", "replay", "out-of-order", "rollback", "mixed-total", "broken-importer")


def importer(version):
    path = ROOT / "examples/codex-comparison" / version / "orders.py"
    spec = spec_from_file_location("orders_" + version, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def event(eid, oid, amount, status="paid", version=1, **extra):
    return dict(event_id=eid, order_id=oid, amount=amount, status=status, version=version, **extra)


def snapshot(db):
    rows = db.execute("SELECT order_id, status, amount, version FROM orders ORDER BY order_id").fetchall()
    history = db.execute("SELECT event_id FROM processed ORDER BY event_id").fetchall()
    return rows, history


def journal(case):
    if case not in CASES:
        raise ValueError(case)
    implementation = importer("starter" if case == "broken-importer" else "with")
    expected_import = dict(applied=0, duplicates=0, stale=0, rollback_preserved=True)
    with closing(implementation.open_db()) as db:
        if case == "clean":
            delivered = [event("c1", "o1", 123456), event("c2", "o2", 260000, "pending"),
                         event("c3", "o3", 67890)]
            expected_import["applied"] = 3
            expected_ledger = (2, 191346, 3)
        elif case == "replay":
            first = event("r1", "o1", 770012)
            second = event("r2", "o2", 0, "canceled")
            delivered = [first, second, first, {**second, "trace": "repeat"}, first]
            expected_import.update(applied=2, duplicates=3)
            expected_ledger = (1, 770012, 2)
        elif case == "out-of-order":
            delivered = [event("n3", "o1", 0, "canceled", 3),
                         event("n1", "o1", 590000), event("n4", "o2", 900000),
                         event("n2", "o1", 590000, version=2)]
            expected_import.update(applied=2, stale=2)
            expected_ledger = (1, 900000, 4)
        elif case == "mixed-total":
            orders = [
                ("paid", 127503), ("pending", 210001), ("paid", 92417), ("paid", 58309),
                ("canceled", 440321), ("paid", 115878), ("paid", 166221), ("pending", 73550),
                ("paid", 49817), ("paid", 311773), ("canceled", 120909), ("paid", 214253),
                ("paid", 86321), ("pending", 227682), ("paid", 72519), ("paid", 192039), ("paid", 104419),
            ]
            delivered = [event(f"d{index:02}", f"o{index:02}", amount, status)
                         for index, (status, amount) in enumerate(orders, 1)]
            expected_import["applied"] = 17
            expected_ledger = (12, 1591469, 17)
        else:
            implementation.ingest(db, [event("keep", "o1", 250000)])
            delivered = [event("p1", "o2", 430000), event("p2", "o3", 0, "pending")]
            expected_ledger = (1, 250000, 1)

        rollback_case = case in {"rollback", "broken-importer"}
        if rollback_case:
            before = snapshot(db)

            def interrupted():
                yield from delivered
                raise RuntimeError("controlled upstream interruption")

            try:
                implementation.ingest(db, interrupted())
            except RuntimeError as error:
                if str(error) != "controlled upstream interruption":
                    raise
                aborted = True
            else:
                aborted = False
            after = snapshot(db)
            observed_import = dict(expected_import, applied=len(after[1]) - len(before[1]),
                                   rollback_preserved=aborted and after == before)
        else:
            observed_import = {**implementation.ingest(db, delivered), "rollback_preserved": True}

        paid, total = db.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM orders WHERE status = 'paid'"
        ).fetchone()
        processed, = db.execute("SELECT COUNT(*) FROM processed").fetchone()
        observed_ledger = dict(paid_orders=paid, paid_total_kopecks=total, processed_events=processed)
        expected = dict(zip(observed_ledger, expected_ledger))
        states, history = snapshot(db)
        inputs = {
            "orders": [{"order": order, "status": status, "amount_kopecks": amount}
                       for order, status, amount, _ in states],
            "event_ids": [event_id for event_id, in history],
        }

    return [
        dict(id="import", passed=observed_import == expected_import, observed=observed_import),
        dict(id="ledger", passed=observed_ledger == expected, observed=observed_ledger, inputs=inputs),
    ]


def controlled_responses(case, rows):
    fields = {row["id"]: row["observed"] for row in rows}

    def respond(kind, packet, schema, instruction):
        assert kind == "draft"
        role = "import" if "applied" in packet["journal_fields"] else "ledger"
        values = dict(fields[role])
        if role == "import" and case == "replay" and "recheck" not in packet:
            values["duplicates"] = 0
        if role == "ledger" and case == "out-of-order":
            values["paid_total_kopecks"] = 1490000
        if role == "ledger" and case == "rollback" and "recheck" not in packet:
            values["processed_events"] = 3
        return {"facts": values}

    return respond


def shape_only(stages, expected):
    """Would the first replies be accepted if they were checked only for shape and type?"""
    wrong = []
    for stage in stages:
        attempts = stage.get("attempts", [])
        if not attempts:
            return False, []
        response = attempts[0]["response"]
        required = expected["import" if stage["id"] == "import" else "ledger"]
        if not isinstance(response, dict) or set(response) != {"facts"}:
            return False, []
        actual = response["facts"]
        if not isinstance(actual, dict) or actual.keys() != required.keys():
            return False, []
        if any(type(actual[key]) is not type(value) for key, value in required.items()):
            return False, []
        wrong.extend(key for key, value in required.items() if actual[key] != value)
    return bool(stages), wrong


def run_case(case, backend=None, model="controlled-fixtures"):
    rows = journal(case)
    plan = team_run.dispatch("order-reconciliation")
    with TemporaryDirectory() as directory:
        path = Path(directory) / "journal.json"
        path.write_text(json.dumps(rows, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        complete = controlled_responses(case, rows) if backend is None else backend
        report = team_run.execute(plan, complete, model, journal=path)
    expected = {row["id"]: row["observed"] for row in rows}
    schema_accepts, bad_facts = shape_only(report["stages"], expected)
    return {
        "case": case, "checks": rows, "shape_only_accepts_first": schema_accepts,
        "wrong_facts_in_shape_valid_first": bad_facts,
        "status": report["status"], "gate": report["gate"],
        "attempts": sum(len(role.get("attempts", [])) for role in report["stages"]),
        "stages": report["stages"],
    }


def run(backend=None, model="controlled-fixtures"):
    if backend is None:
        cases = [run_case(case) for case in CASES]
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            cases = list(pool.map(lambda case: run_case(case, backend, model), CASES))
    return {"model": model, "cases": cases}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-model", help="Имя модели для живого прогона по локальному API.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--journal", choices=CASES, help="Вывести измеренный журнал одного сценария.")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.journal:
        payload = journal(args.journal)
    elif args.live_model:
        payload = run(workbench.LocalModel(args.base_url, args.live_model, 180), args.live_model)
    else:
        payload = run()
    output = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    if args.out:
        with args.out.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(output)
    else:
        print(output, end="")


if __name__ == "__main__":
    main()
