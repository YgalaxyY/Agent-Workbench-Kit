"""Render a saved team run as a portable HTML report."""
from html import escape
import json
from pathlib import Path
from string import Template


MAX_REPORT_BYTES = 5_000_000
RUN_STATUS = {"ready_for_review": "Готов к ревью", "blocked": "Заблокирован"}
STAGE_STATUS = {"verified": "Проверено", "blocked": "Заблокировано"}
ATTEMPT_STATUS = {"accepted": "Принят", "rejected": "Отклонён"}


def plain(value):
    return escape(str(value))


def data(value):
    return plain(json.dumps(value, ensure_ascii=False, indent=2))


def mismatch_line(mismatch):
    if "fact" not in mismatch:
        return f'<li>{plain(mismatch.get("error", "Расхождение"))}</li>'
    received = "поле отсутствует" if mismatch.get("missing") else data(mismatch["received"])
    return (f'<li><code>{plain(mismatch["fact"])}</code> · {plain(mismatch["check_ref"])} '
            f'· получено <code>{received}</code> · в журнале <code>{data(mismatch["expected"])}</code></li>')


def attempt_view(attempt):
    errors = "".join(mismatch_line(item) for item in attempt.get("mismatches", []))
    list_view = f'<ul class="differences">{errors}</ul>' if errors else ""
    status = ATTEMPT_STATUS.get(attempt["status"], attempt["status"])
    style = "bad" if attempt["status"] == "rejected" else "good"
    return (f'<details class="attempt"><summary>Попытка {plain(attempt["attempt"])}'
            f'<span class="tag {style}">{plain(status)}</span></summary>'
            f'{list_view}<pre>{data(attempt["response"])}</pre></details>')


def stage_view(stage):
    attempts = stage.get("attempts", [])
    state = stage["status"]
    status = STAGE_STATUS.get(state, state)
    result = stage.get("result", {})
    fields = ""
    if "facts" in result:
        rows = []
        journal = result.get("journal_fields", {})
        for field, value in result["facts"].items():
            ref = journal.get(field, {}).get("check_ref", "")
            rows.append(f'<li><code>{plain(field)}</code> <strong>{data(value)}</strong> '
                        f'<span class="muted">{plain(ref)}</span></li>')
        fields = '<ul class="facts">' + "".join(rows) + '</ul>'
    if findings := result.get("items"):
        rows = [f'<li>{plain(item["claim"])} '
                f'<span class="muted">{plain(" · ".join(item["refs"]))}</span></li>' for item in findings]
        fields += '<ul class="facts">' + "".join(rows) + '</ul>'
    message = stage.get("error", result.get("reason", result.get("summary", "")))
    note = f'<p class="stage-note">{plain(message)}</p>' if message else ""
    retries = "".join(attempt_view(attempt) for attempt in attempts)
    style = "bad" if state == "blocked" else "good"
    return (f'<article class="stage"><div class="stage-title"><h3>{plain(stage["specialist"])}</h3>'
            f'<span class="tag {style}">{plain(status)}</span></div>{note}{fields}{retries}</article>')


def highlight(stages):
    for stage in stages:
        attempts = stage.get("attempts", [])
        for index, attempt in enumerate(attempts):
            for mismatch in attempt.get("mismatches", []):
                if "fact" not in mismatch:
                    continue
                value = "Поле отсутствует" if mismatch.get("missing") else data(mismatch["received"])
                after = attempts[index + 1] if index + 1 < len(attempts) else None
                response = after["response"] if after else None
                values = response.get("facts") if isinstance(response, dict) else None
                retry = "—"
                if after:
                    retry = "Поле отсутствует"
                    if isinstance(values, dict) and mismatch["fact"] in values:
                        retry = data(values[mismatch["fact"]])
                verdict = "good" if after and after["status"] == "accepted" else "neutral"
                return (f'<section class="audit" aria-labelledby="audit-heading">'
                        f'<h2 id="audit-heading">Сверка с журналом</h2>'
                        f'<p class="audit-meta">{plain(stage["specialist"])} · '
                        f'<code>{plain(mismatch["fact"])}</code> · {plain(mismatch["check_ref"])}</p>'
                        f'<dl class="compare"><div class="bad"><dt>Отклонённый ответ</dt><dd>{value}</dd></div>'
                        f'<div><dt>В журнале</dt><dd>{data(mismatch["expected"])}</dd></div>'
                        f'<div class="{verdict}"><dt>Повторный ответ</dt><dd>{retry}</dd></div></dl></section>')
    return ""


def check_view(check, number):
    passed = "Пройдена" if check["passed"] else "Провалена"
    style = "good" if check["passed"] else "bad"
    return (f'<article class="check"><div class="stage-title"><h3>T1:{number} '
            f'<code>{plain(check["id"])}</code></h3><span class="tag {style}">{passed}</span></div>'
            f'<pre>{data(check["observed"])}</pre></article>')


def render(run):
    try:
        if run["schema"] != 1 or not isinstance(run["stages"], list) or not isinstance(run["checks"], list):
            raise ValueError("Нужен JSON-отчёт команды Workbench версии 1.")
        stages, checks = run["stages"], run["checks"]
        passed = sum(check["passed"] is True for check in checks)
        retries = sum(max(0, len(stage.get("attempts", [])) - 1) for stage in stages)
        state = run["status"]
        status = RUN_STATUS.get(state, state)
        template = Template(Path(__file__).with_name("team_report.html").read_text(encoding="utf-8"))
        replayed = ('<p class="replay">Контрольное воспроизведение сохранённого ответа. '
                    'Повторный запрос обработала локальная модель.</p>') if "replayed_first_answer" in run else ""
        return template.substitute(
            task=plain(run["task"]), profile=plain(run["profile"]), model=plain(run["model"]),
            status=plain(status), status_class="good" if state == "ready_for_review" else "bad",
            passed=passed, check_count=len(checks), role_count=len(stages), retry_count=retries,
            replayed=replayed, highlight=highlight(stages),
            roles="".join(stage_view(stage) for stage in stages),
            journal="".join(check_view(check, index) for index, check in enumerate(checks, 1)),
            sources=data({"sources": run.get("sources", []), "evidence": run.get("evidence", {})}),
        )
    except (KeyError, TypeError, AttributeError) as error:
        raise ValueError("Нужен JSON-отчёт команды Workbench версии 1.") from error


def write(source, destination):
    with source.open("rb") as input_file:
        raw = input_file.read(MAX_REPORT_BYTES + 1)
    if len(raw) > MAX_REPORT_BYTES:
        raise ValueError("Отчёт превышает 5 МБ.")
    document = render(json.loads(raw))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8", newline="\n") as output:
        output.write(document)
