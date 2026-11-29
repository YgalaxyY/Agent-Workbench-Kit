"""Переносимый маршрутизатор Codex Studio."""
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HOST_SKILLS = {
    "documents": ("docx", "word", "документ word"),
    "presentations": ("pptx", "powerpoint", "презентаци"),
    "spreadsheets": ("xlsx", "excel", "google sheets"),
    "pdf": ("pdf",),
}


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).lower().replace("ё", "е").split())


def has(text, term):
    term = norm(term)
    if term == "план" or term.isascii():
        return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text))
    return term in text


def negated(text, term):
    prefix = r"(?:без|не\s+(?:нужен|нужна|нужно|надо|делай|используй|проводить))\s+"
    return bool(re.search(prefix + r"(?:(?:никакого|отдельного|нового|полного|лишнего)\s+)?" + re.escape(norm(term)), text))


def load_methods(root=ROOT):
    return read_json(root / "registry/methods.json")


def route(task, methods=None):
    """Кандидаты эвристики Studio в порядке веса."""
    text = re.sub(
        r"\bне\s+(?:составляй|сравнивай|делай|используй|проводи|исправляй|обучай|задавай)\b[^.;:!?]*",
        " ",
        norm(task),
    )
    if ("readme" in text and "замени" in text) or "переименуй переменную" in text:
        return []

    ranked = []
    for method in methods if methods is not None else load_methods():
        hits = [word for word in method["keywords"] if has(text, word) and not negated(text, word)]
        ident = method["id"]
        if ident == "design" and re.search(r"сетев\w*\s+интерфейс", text):
            hits = [word for word in hits if word != "интерфейс"]
        if ident == "research" and re.search(r"источник\s+(?:утечк|ошибк|сбо)", text):
            hits = [word for word in hits if word != "источник"]
        if ident == "debug":
            explanation = any(word in text for word in ("объясни", "что значит", "что такое"))
            fix_requested = any(word in text for word in ("исправь", "почини", "debug"))
            typo = any(word in text for word in ("опечатк", "орфограф", "typo"))
            failure = any(word in text for word in ("падает", "не работает", "traceback", "bug", "regression"))
            if (explanation and not fix_requested) or (typo and not failure):
                continue
        score = sum(method["keywords"][word] for word in hits)
        if score >= 4:
            ranked.append({
                "method": ident,
                "name": method["name"],
                "skill": method["skill"],
                "score": score,
                "signals": hits,
                "sources": method["sources"],
                "acceptance": method["test"],
            })

    ranked.sort(key=lambda item: -item["score"])
    if any(item["method"] == "debug" for item in ranked):
        ranked = [
            item for item in ranked
            if (item["method"], item["signals"]) != ("review", ["проверь изменения"])
        ]
    return ranked[:3]


def plan(task):
    methods = route(task)
    candidates = []
    for method in methods:
        skill = method["skill"]
        candidates.append({
            **method,
            "path": f".agents/skills/{skill}/SKILL.md",
        })
    text = norm(task)
    return {
        "mode": "advisory_only",
        "primary": methods[0]["method"] if methods else "direct",
        "methods": candidates,
        "native_skill_candidates": [
            {"family": family, "availability": "check_in_current_session"}
            for family, terms in HOST_SKILLS.items() if any(has(text, term) for term in terms)
        ],
        "scope_note": "Сохрани тип запроса, ограничения и разрешения пользователя. Прочитай основную процедуру по показанному пути.",
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Подбор процедур Agent-Workbench.")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan").add_argument("task")
    args = parser.parse_args()
    try:
        print(json.dumps(plan(args.task), ensure_ascii=False, indent=2))
    except (OSError, ValueError):
        sys.exit("Не удалось прочитать реестр процедур.")
