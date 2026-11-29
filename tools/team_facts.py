"""Validate structured role output against named fields of a check journal."""

import workbench


SCALARS = {str: "string", int: "integer", bool: "boolean"}


def bind(spec, checks, references):
    facts = {}
    for name, rule in spec.items():
        check, field = rule["check"], rule["field"]
        values = checks.get(check, {}).get("observed")
        if not isinstance(values, dict) or field not in values or type(values[field]) not in SCALARS:
            raise workbench.WorkbenchError(f"Для факта {name} нет скалярного поля {check}.{field} в журнале.")
        facts[name] = {"check_ref": references[check][0], "field": field, "expected": values[field]}
    return facts


def checked_response(complete, kind, packet, instructions, facts, attempts):
    fact_fields = {name: {"type": SCALARS[type(item["expected"])]} for name, item in facts.items()}
    schema = {
        "type": "object",
        "properties": {"facts": {"type": "object", "properties": fact_fields,
                                 "required": list(facts), "additionalProperties": False}},
        "required": ["facts"],
        "additionalProperties": False,
    }
    journal = {name: {key: item[key] for key in ("check_ref", "field")} for name, item in facts.items()}
    payload = {**packet, "journal_fields": journal}
    if packet.get("derive_from_check_inputs"):
        method = "Рассчитай значения из inputs той записи checks, на которую указывает check_ref."
    else:
        method = "Найди каждое значение по check_ref и field в наблюдениях checks."
    prompt = instructions + "\nВерни объект facts. " + method

    for number in (1, 2):
        response = complete(kind, payload, schema, prompt)
        values = response.get("facts") if isinstance(response, dict) else None
        if not isinstance(values, dict):
            values = {}
        mismatches = []
        for name, item in facts.items():
            expected = item["expected"]
            received = values.get(name)
            if name not in values or type(received) is not type(expected) or received != expected:
                mismatches.append({"fact": name, "received": received, "missing": name not in values, **item})
        invalid_shape = not isinstance(response, dict) or set(response) != {"facts"} or bool(values.keys() - facts.keys())
        if invalid_shape:
            mismatches.append({"error": "Верни только объект facts с назначенными полями."})
        attempts.append({"attempt": number, "status": "rejected" if mismatches else "accepted",
                         "response": response, "mismatches": mismatches})
        if not mismatches:
            return {"facts": values, "journal_fields": journal}
        payload = {**payload, "recheck": mismatches}
        prompt += "\nОтвет отклонён. Сверь указанные поля ещё раз с теми же наблюдениями."

    raise workbench.WorkbenchError("Повторный ответ расходится с журналом проверок.")
