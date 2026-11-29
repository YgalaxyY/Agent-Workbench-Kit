"""Dispatch an engineering task to narrowly scoped specialists and a release lead."""
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
from time import monotonic
from uuid import uuid4

import catalog_release_checks
import studio
import team_facts
import team_report
import workbench


ROOT = studio.ROOT
CHECKS = {"catalog-release": catalog_release_checks.checks}


def read(path):
    file = (ROOT / path).resolve()
    if not file.is_relative_to(ROOT) or not file.is_file():
        raise workbench.WorkbenchError(f"Нет входного файла в проекте: {path}")
    with file.open("rb") as stream:
        raw = stream.read(64_001)
    if len(raw) > 64_000:
        raise workbench.WorkbenchError(f"Слишком большой входной файл: {path}")
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    return text, sha256(text.encode("utf-8")).hexdigest()


def dispatch(profile, task=None):
    profiles = studio.read_json(ROOT / "registry/teams.json")
    if profile not in profiles:
        raise workbench.WorkbenchError(f"Неизвестный профиль. Доступно: {', '.join(profiles)}.")
    configured = profiles[profile]
    task = configured["task"] if task is None else task.strip()
    if not task or len(task) > workbench.MAX_TASK_CHARS:
        raise workbench.WorkbenchError("Укажи непустую задачу длиной до 3 000 символов.")
    return {"profile": profile, **configured, "task": task}


def excerpt(request, source_id):
    name = request["path"]
    text, digest = read(name)
    lines = text.splitlines()
    start, end = 1, len(lines)
    if symbol := request.get("symbol"):
        candidates = [node for node in ast.parse(text, filename=name).body
                      if isinstance(node, ast.FunctionDef) and node.name == symbol]
        if len(candidates) != 1:
            raise workbench.WorkbenchError(f"В {name} не найдена единственная функция {symbol}.")
        start, end = candidates[0].lineno, candidates[0].end_lineno
    inspected = lines[start - 1:end]
    if not inspected or sum(len(line) for line in inspected) > workbench.MAX_SOURCE_BYTES:
        raise workbench.WorkbenchError(f"Сузь входной фрагмент: {name}.")
    evidence = {
        f"{source_id}:{line}": {"path": name, "line": line, "text": value}
        for line, value in enumerate(inspected, start)
        if value.strip()
    }
    return {"path": name, "sha256": digest, "start": start, "end": end}, evidence


def rendered(evidence):
    return [f"{ref} [{record['path']}] {record['text']}" for ref, record in evidence.items()]


def check_evidence(observations, path):
    return {row["id"]: (f"T1:{index}", {
        "path": path, "line": index,
        "text": json.dumps({
            "id": row["id"], "passed": row["passed"], "observed": row["observed"],
        }, ensure_ascii=False),
    }) for index, row in enumerate(observations, 1)}

def assignment_schema(allowed, reviewing):
    sources = [ref for ref in allowed if ref.startswith("S") and (reviewing or not ref.startswith("S1:"))]
    observations = [ref for ref in allowed if ref.startswith("T1:")]
    properties = {
        "claim": {"type": "string"},
        "source_ref": {"type": "string", "enum": sources},
        "check_ref": {"type": "string", "enum": observations},
    }
    fields = {
        "type": "array", "minItems": 1, "maxItems": 3, "items": {
            "type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False,
        },
    }
    base = workbench.REVIEW if reviewing else workbench.DRAFT
    return {**base, "properties": {**base["properties"], "items": fields}}


def discharge(response, schema):
    fields = schema["properties"]["items"]["items"]["properties"]
    try:
        findings = []
        for item in response["items"]:
            if (set(item) != set(fields)
                    or item["source_ref"] not in fields["source_ref"]["enum"]
                    or item["check_ref"] not in fields["check_ref"]["enum"]):
                raise workbench.WorkbenchError("Выбрана строка или проверка вне назначенного пакета.")
            findings.append({"claim": item["claim"], "refs": [item["source_ref"], item["check_ref"]]})
    except (KeyError, TypeError) as error:
        raise workbench.WorkbenchError("Нужно подтверждение строкой исходника и результатом проверки.") from error
    return {**response, "items": findings}


def read_journal(path):
    with path.open("rb") as stream:
        raw = stream.read(64_001)
    if len(raw) > 64_000:
        raise workbench.WorkbenchError("Журнал проверок превышает 64 КБ.")
    checks = json.loads(raw)
    if not isinstance(checks, list) or not checks or any(
        not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]
        or type(row.get("passed")) is not bool or not isinstance(row.get("observed"), dict)
        for row in checks
    ) or len({row["id"] for row in checks}) != len(checks):
        raise workbench.WorkbenchError("Журнал должен содержать уникальные проверки id, passed и observed.")
    return checks, sha256(raw).hexdigest()


def execute(plan, complete, model, journal=None):
    automatic = plan.get("decision") == "verified-facts"
    if automatic and (not plan["specialists"] or any(not role.get("facts") for role in plan["specialists"])):
        raise workbench.WorkbenchError("Автоматическое решение требует назначенных фактов у каждой роли.")
    manifest = []
    if journal is not None and "journal" not in plan:
        raise workbench.WorkbenchError("Этот профиль получает наблюдения из встроенной проверки.")
    if "journal" in plan:
        journal_path = Path(journal).resolve() if journal is not None else ROOT / plan["journal"]
        checks, digest = read_journal(journal_path)
        evidence_path = journal_path.name if journal is not None else plan["journal"]
        manifest.append({"path": evidence_path, "sha256": digest})
    else:
        checks = CHECKS[plan["checks"]]()
        evidence_path = "tool:catalog_release_checks"
    observed = check_evidence(checks, evidence_path)
    checks_by_id = {row["id"]: row for row in checks}
    brief, brief_evidence = excerpt({"path": plan["brief"]}, "S1")
    manifest.append(brief)
    previous = {}
    if path := plan.get("baseline"):
        raw, digest = read(path)
        observations = json.loads(raw)
        manifest.append({"path": path, "sha256": digest})
        previous = {
            f"T0:{index}": {
                "path": path, "line": index,
                "text": json.dumps({"id": row["id"], "passed": row["passed"],
                                    "observed": row["observed"]}, ensure_ascii=False),
            }
            for index, row in enumerate(observations, 1) if not row["passed"]
        }
    base = {"task": plan["task"], "brief": rendered(brief_evidence)}
    gate_passed = bool(checks) and all(row["passed"] for row in checks)
    report = {"schema": 1, "profile": plan["profile"], "task": plan["task"], "model": model,
              "sources": manifest, "checks": checks, "gate": "pass" if gate_passed else "fail"}
    if automatic:
        report["decision_source"] = "journal_and_facts"
        if not gate_passed:
            return {**report, "stages": [], "evidence": {}, "status": "blocked"}
    evidence = {**brief_evidence, **dict(observed.values()), **previous}
    work = []

    for role in plan["specialists"]:
        assigned_checks = dict(observed[name] for name in role["checks"])
        assigned_sources = {}
        for source in role["sources"]:
            record, lines = excerpt(source, f"S{len(manifest) + 1}")
            manifest.append(record)
            assigned_sources.update(lines)
        evidence.update(assigned_sources)
        packet = {**base, "source": rendered(assigned_sources), "checks": rendered(assigned_checks)}
        if role.get("derive_from_check_inputs"):
            visible = {}
            for name in role["checks"]:
                inputs = checks_by_id[name].get("inputs")
                if not isinstance(inputs, dict):
                    raise workbench.WorkbenchError(f"Для проверки {name} нет входных строк.")
                ref, record = observed[name]
                visible[ref] = {**record, "text": json.dumps({"id": name, "inputs": inputs}, ensure_ascii=False)}
            packet.update(checks=rendered(visible), derive_from_check_inputs=True)
        allowed = {**brief_evidence, **assigned_sources, **assigned_checks}
        if role.get("compare_baseline"):
            allowed.update(previous)
            packet["baseline_failures"] = rendered(previous)
        work.append((role, packet, allowed))

    def call(role, packet, allowed, reviewing=False):
        started = monotonic()
        instructions, prompt_sha = read(role["prompt"])
        skill_path = f".agents/skills/{role['skill']}/SKILL.md"
        skill, skill_sha = read(skill_path)
        stage = {"id": role["id"], "specialist": role["name"], "prompt": role["prompt"],
                 "prompt_sha256": prompt_sha, "skill": skill_path, "skill_sha256": skill_sha,
                 "available_refs": sorted(allowed), "status": "verified"}
        kind = "review" if reviewing else "draft"
        try:
            payload = {**packet, "procedure": skill}
            if spec := role.get("facts"):
                assigned = {name: checks_by_id[name] for name in role["checks"]}
                facts = team_facts.bind(spec, assigned, observed)
                stage["attempts"] = []
                result = team_facts.checked_response(complete, kind, payload, instructions, facts,
                                                     stage["attempts"])
            else:
                schema = assignment_schema(allowed, reviewing)
                result = discharge(complete(kind, payload, schema, instructions + (
                    "\nДля каждого вывода выбери source_ref из строк исходника и check_ref из T1. "
                    "Перефразируй конкретное наблюдение, опираясь на эти две ссылки."
                )), schema)
                workbench.validate(kind, result, allowed)
            stage["result"] = result
        except workbench.WorkbenchError as error:
            stage.update(status="blocked", error=str(error))
        stage["elapsed_ms"] = round((monotonic() - started) * 1000)
        return stage

    with ThreadPoolExecutor(max_workers=len(work)) as pool:
        jobs = [pool.submit(call, *packet) for packet in work]
        stages = [job.result() for job in jobs]

    def cited(stages):
        refs = dict.fromkeys(ref for stage in stages for item in stage.get("result", {}).get("items", [])
                             for ref in item["refs"])
        refs.update(dict.fromkeys(item["check_ref"] for stage in stages
                                  for item in stage.get("result", {}).get("journal_fields", {}).values()))
        return {ref: evidence[ref] for ref in refs}

    status = "blocked"
    if all(stage["status"] == "verified" for stage in stages):
        if automatic:
            status = "ready_for_review"
        else:
            lead_inputs = {**brief_evidence, **dict(observed.values()), **cited(stages)}
            lead = call(plan["lead"], {**base, "specialist_reports": [
                {"specialist": stage["specialist"], **stage["result"]} for stage in stages
            ], "checks": rendered(dict(observed.values())), "evidence": rendered(lead_inputs)},
                        lead_inputs, reviewing=True)
            stages.append(lead)
            if gate_passed and lead.get("result", {}).get("verdict") == "accept":
                status = "ready_for_review"
    return {**report, "stages": stages, "evidence": cited(stages), "status": status}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parts = parser.add_subparsers(dest="command", required=True)
    preview = parts.add_parser("plan", help="Показать, кому и с какими материалами уйдёт задача.")
    run = parts.add_parser("run", help="Выполнить локальный прогон и сохранить отчёт.")
    report_view = parts.add_parser("report", help="Собрать HTML из сохранённого отчёта.")
    report_view.add_argument("source", type=Path)
    report_view.add_argument("--out", type=Path, required=True)
    for command in (preview, run):
        command.add_argument("profile")
        command.add_argument("--task", help="Уточнить формулировку задачи в рамках профильной команды.")
    run.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    run.add_argument("--model", required=True)
    run.add_argument("--timeout", type=int, default=180)
    run.add_argument("--out", type=Path)
    run.add_argument("--journal", type=Path, help="Локальный журнал проверок для профиля с проверяемыми фактами.")
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            team_report.write(args.source, args.out)
            print(args.out)
            return 0
        plan = dispatch(args.profile, args.task)
        if args.command == "plan":
            workbench.print_json(plan)
            return 0
        if args.timeout <= 0:
            raise workbench.WorkbenchError("Время ожидания должно быть положительным.")
        path = args.out or Path(".workbench/runs") / (uuid4().hex + "-team.json")
        if path.exists():
            raise workbench.WorkbenchError("Выходной отчёт уже существует.")
        complete = workbench.LocalModel(args.base_url, args.model, args.timeout)
        report = execute(plan, complete, args.model, journal=args.journal)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as output:
            json.dump(report, output, ensure_ascii=False, indent=2)
            output.write("\n")
        workbench.print_json({"status": report["status"], "gate": report["gate"],
                              "checks": sum(check["passed"] for check in report["checks"]),
                              "specialists": [{"name": stage["specialist"], "status": stage["status"],
                                               **({"error": stage["error"]} if "error" in stage else {}),
                                               **({"verdict": stage["result"]["verdict"]}
                                                  if "verdict" in stage.get("result", {}) else {})}
                                              for stage in report["stages"]],
                              "report": str(path)})
        return 0 if report["status"] == "ready_for_review" else 2
    except (workbench.WorkbenchError, OSError, ValueError, KeyError) as error:
        print(f"Операция не завершена: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
