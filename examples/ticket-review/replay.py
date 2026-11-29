"""Replay an observed bad first answer, then ask the local model to correct it."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import team_run
import workbench


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    parser.add_argument("--model", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.out.exists():
        parser.error("Выходной отчёт уже существует.")
    recorded = json.loads(Path(__file__).with_name("rejected-qa.json").read_text(encoding="utf-8"))
    live = workbench.LocalModel(args.base_url, args.model, 180)

    def complete(kind, packet, schema, instruction):
        if "issued_tickets" in packet.get("journal_fields", {}) and "recheck" not in packet:
            return recorded["response"]
        return live(kind, packet, schema, instruction)

    report = team_run.execute(team_run.dispatch("ticket-review"), complete, args.model)
    report["replayed_first_answer"] = {"role": "qa", **recorded}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x", encoding="utf-8") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    print(report["status"])
    return 0 if report["status"] == "ready_for_review" else 2


if __name__ == "__main__":
    raise SystemExit(main())
