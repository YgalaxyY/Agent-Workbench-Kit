"""Issue structured fact questions in a fresh native Codex CLI session."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import workbench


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


def codex_request(task, payload, schema, model, recheck=None, effort="medium"):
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
            "-c", "approval_policy=never", "-c", f"model_reasoning_effort={effort}",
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
