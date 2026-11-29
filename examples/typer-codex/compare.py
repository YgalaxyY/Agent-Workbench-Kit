"""Compare a native Codex CLI response with the real Workbench validator."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from probe import CONTRACT


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))

import team_run
import workbench


BUILD_KEYS = {"baseline": "baseline", "click-upgrade": "click", "typer-upgrade": "typer"}


def classify(record):
    if not record["type_error"]:
        return ""
    if "TyperArgument.make_metavar" in record["diagnostic"]:
        return "argument"
    if "Parameter.make_metavar" in record["diagnostic"]:
        return "parameter"
    return "other"


def make_journal(probe):
    measurements = {(row["build"], row["case"]): row for row in probe["records"]}
    if len(measurements) != len(probe["records"]) or len(measurements) != len(BUILD_KEYS)*len(CONTRACT):
        raise ValueError("Incomplete command matrix")
    rows = []
    for case, args, expected in CONTRACT:
        grouped = {"case": case, "expected": expected}
        for build, key in BUILD_KEYS.items():
            row = measurements[(build, case)]
            if row["expected_exit"] != expected or row["args"] != args:
                raise ValueError(f"Contract mismatch for {build}, {case}")
            grouped[key] = [row["exit"], classify(row), row["stderr_usage"]]
        rows.append(grouped)

    def matches(row, key):
        return row[key][0] == row["expected"]

    observed = {
        "baseline_passed": sum(matches(row, "baseline") for row in rows),
        "click_upgrade_passed": sum(matches(row, "click") for row in rows),
        "typer_upgrade_passed": sum(matches(row, "typer") for row in rows),
        "click_type_errors": sum(bool(row["click"][1]) for row in rows),
        "parameter_type_errors": sum(row["click"][1] == "parameter" for row in rows),
        "typer_argument_type_errors": sum(row["click"][1] == "argument" for row in rows),
        "lost_help_commands": sum("help" in row["case"] and matches(row, "baseline") and not matches(row, "click")
                                  for row in rows),
        "lost_input_errors": sum(row["expected"] == 2 and matches(row, "baseline") and not matches(row, "click")
                                 for row in rows),
        "typer_recovered": sum(not matches(row, "click") and matches(row, "typer") for row in rows),
        "stable_stderr_usage": sum(row["expected"] == 2 and matches(row, "baseline") and matches(row, "typer")
                                   and row["baseline"][2] and row["typer"][2] for row in rows),
        "allow_click_only": all(matches(row, "click") for row in rows),
        "allow_typer_fix": all(matches(row, "typer") for row in rows),
    }
    return [{"id": "matrix", "passed": True, "observed": observed, "inputs": {"rows": rows}}]


def response_schema(expected):
    fields = {name: {"type": "boolean" if type(value) is bool else "integer"} for name, value in expected.items()}
    return {
        "type": "object", "properties": {"facts": {"type": "object", "properties": fields,
                                                   "required": list(fields), "additionalProperties": False}},
        "required": ["facts"], "additionalProperties": False,
    }


def differences(reply, expected):
    values = reply.get("facts", {}) if isinstance(reply, dict) else {}
    shape_ok = (isinstance(reply, dict) and set(reply) == {"facts"}
                and isinstance(values, dict) and values.keys() == expected.keys()
                and all(type(values[key]) is type(value) for key, value in expected.items()))
    return shape_ok, {key: {"reported": values[key], "measured": value}
                      for key, value in expected.items() if shape_ok and values[key] != value}


def payload_for(journal):
    return json.dumps(journal[0]["inputs"], ensure_ascii=False, separators=(",", ":"))


def codex_request(task, payload, schema, model, recheck=None):
    prompt = ("Реши задачу по приведённой матрице. Весь вход передан в сообщении. "
              "Команды и инструменты не запускай. Верни только объект facts по заданной схеме. "
              "Вычисли каждое поле по наблюдениям.\n\n" + task + "\n\n" + payload)
    if recheck is not None:
        prompt += "\n\nWorkbench нашёл расхождения. Перепроверь эти поля по наблюдениям: "
        prompt += json.dumps(recheck, ensure_ascii=False)
    with TemporaryDirectory() as folder:
        cwd = Path(folder)
        output = cwd/"answer.json"
        description = cwd/"schema.json"
        description.write_text(json.dumps(schema), encoding="utf-8")
        run = subprocess.run([
            "codex", "exec", "--ignore-user-config", "--ignore-rules", "--ephemeral",
            "--skip-git-repo-check", "--sandbox", "read-only", "--model", model,
            "-c", "approval_policy=never", "-c", "model_reasoning_effort=medium",
            "--json", "--output-schema", str(description), "--output-last-message", str(output), "-",
        ], cwd=cwd, input=prompt.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=320)
        if run.returncode or not output.is_file():
            raise workbench.WorkbenchError("Не удалось получить ответ Codex CLI.")
        events = [json.loads(line) for line in run.stdout.decode("utf-8").splitlines()]
        turns = [event for event in events if event["type"] == "turn.completed"]
        if len(turns) != 1 or any(event.get("item", {}).get("type") == "command_execution" for event in events):
            raise workbench.WorkbenchError("Ожидался один прогон Codex без команд.")
        answer = json.loads(output.read_text(encoding="utf-8-sig"))
        return answer, {"request_sha256": sha256(prompt.encode("utf-8")).hexdigest(), "agent_turns": 1}


def orchestrate(journal, standalone, ask_workbench, model):
    plan = team_run.dispatch("typer-compatibility")
    expected = journal[0]["observed"]
    shape_ok, wrong = differences(standalone, expected)
    if expected["allow_click_only"]:
        raise ValueError("The measured matrix did not reproduce the Click-only regression")
    with TemporaryDirectory() as folder:
        path = Path(folder)/"observations.json"

        def execute(rows, complete):
            path.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
            return team_run.execute(plan, complete, model, journal=path)

        def complete(kind, packet, schema, instructions):
            assert kind == "draft" and schema == response_schema(expected)
            return ask_workbench(packet.get("recheck"))

        audited = execute(journal, complete)
        accepted = (audited["stages"][0].get("result", {}).get("facts")
                    if audited["stages"] else None)

        def unexpected(*args):
            raise AssertionError("Rejected build must stop before a model call")

        broken = execute([{**journal[0], "passed": expected["allow_click_only"]}], unexpected)

        fixed = None
        if accepted is not None:
            fixed = execute([{**journal[0], "passed": expected["allow_typer_fix"]}],
                            lambda *args: {"facts": accepted})
    return {
        "model": model,
        "standalone_codex": {"response": standalone, "schema_accepts": shape_ok, "mismatches": wrong},
        "workbench_audit": audited,
        "release_gates": {
            "click_only": {"status": broken["status"], "gate": broken["gate"], "model_calls": len(broken["stages"])},
            "typer_fix": {"status": fixed["status"], "gate": fixed["gate"], "uses_verified_facts": True} if fixed else None,
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--journal-out", type=Path)
    parser.add_argument("--model", default="gpt-6.2-sol")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    data = json.loads(args.probe.read_text(encoding="utf-8"))
    journal = make_journal(data)
    if args.journal_out:
        with args.journal_out.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(journal, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    task = (ROOT/"prompts/typer-compatibility/review.md").read_text(encoding="utf-8")
    schema = response_schema(journal[0]["observed"])
    payload = payload_for(journal)
    standalone, receipt = codex_request(task, payload, schema, args.model)
    receipts = [{"mode": "standalone", **receipt}]

    def ask_workbench(notes):
        response, evidence = codex_request(task, payload, schema, args.model, notes)
        receipts.append({"mode": "workbench-recheck" if notes is not None else "workbench-first", **evidence})
        return response

    result = orchestrate(journal, standalone, ask_workbench, args.model)
    result["codex_turns"] = receipts
    with args.out.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


if __name__ == "__main__":
    main()
