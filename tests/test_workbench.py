import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import agent_context as bridge
import studio

CATALOG = studio.read_json(bridge.CATALOG)
EDITORIAL = "BMC-0228"
RUFF = "AUTO-40c2c54a4c6490e8e3"
NOW = "2026-11-29T15:00:00+00:00"

# The first two draw on Studio's real trials. The rest are realistic acceptance requests.
CASES = (
    ("Почини устаревшую выдачу поиска после обновления реестра", "debug", "BMC-0144"),
    ("Проверь факт по первоисточнику: нужны ли эти три роли для независимого ревью?", "research", "BMC-0051"),
    ("Проверь факт: как узнать, что статья подтверждает научный вывод? Найди источник.", "research", "BMC-0051"),
    ("Проверь адаптивность интерфейса поиска на сайте и доступность через клавиатуру", "design", "BMC-0151"),
    ("Научи меня читать numpy broadcasting, не показывай ответ сразу", "learning", EDITORIAL),
    ("Составь план миграции каталога с критериями. Пока ничего не меняй.", "planning", "BMC-0048"),
    ("Продолжи предыдущую задачу по сохранённому контексту", "context", "BMC-0145"),
    ("Только ревью: проверь изменения в импорте каталога и найди риски. Файлы не меняй.", "review", "BMC-0144"),
    ("Исправь опечатку в строке README", "direct", None),
    ("Объясни, что значит traceback. Не исправляй.", "direct", None),
    ("Покажи Ruff", "direct", RUFF),
    (RUFF, "direct", RUFF),
)


def upstream(records):
    return {
        "schema": 1,
        "updated_at": NOW,
        "resources": records,
        "tasks": [
            {"id": task_id, "steps": [{"resources": [records[0]["id"]] if task_id == "code" else []}]}
            for task_id in sorted(bridge.TASKS)
        ],
    }


class WorkbenchTest(unittest.TestCase):
    def test_representative_requests(self):
        with patch.object(bridge, "CACHE", ROOT / "registry/no-cache-for-tests.json"):
            for request, route, resource in CASES:
                with self.subTest(request=request):
                    selection = bridge.context(request, CATALOG)
                    self.assertEqual(selection["primary"], route)
                    self.assertEqual(selection["mode"], "advisory_only")
                    self.assertLessEqual(len(selection["resources"]), 4)
                    ids = [entry["id"] for entry in selection["resources"]]
                    if resource:
                        self.assertIn(resource, ids)
                    else:
                        self.assertEqual(ids, [])
                    if route == "learning":
                        self.assertEqual(ids[0], EDITORIAL)

    def test_exact_title_tie_prefers_editorial(self):
        row = {"section": "prog", "topics": [], "reviewed_on": None, "title": "Sample Tool"}
        snapshot = {
            "resources": [{**row, "id": RUFF}, {**row, "id": EDITORIAL}],
            "editorial": [EDITORIAL],
        }
        catalog = [{"id": EDITORIAL, "title": "Sample Tool", "terms": "", "note": "", "url": None}]
        matches = bridge.rank_resources("Sample Tool", [], snapshot, catalog)
        self.assertEqual([row["id"] for row in matches], [EDITORIAL, RUFF])

    def test_bundled_snapshot_and_reference_search(self):
        bundled = bridge.load_projection(bridge.SNAPSHOT, CATALOG)
        rows = bridge.directory(bundled)
        self.assertGreater(len(rows), len(CATALOG))
        self.assertEqual(len(rows), len({row["id"] for row in rows}))
        method_sources = {ident for method in studio.load_methods() for ident in method["sources"]}
        self.assertTrue(method_sources.issubset({item["id"] for item in rows}))
        picked = bridge.directory(bundled, "RUFF", topic="code", section="prog")
        self.assertEqual([row["id"] for row in picked], [RUFF])
        self.assertEqual(picked[0]["tier"], "reference")
        self.assertEqual(picked[0]["url"], bridge.SITE + "catalog.html?resource=" + RUFF)
        self.assertNotIn("reference_url", picked[0])

    def test_only_curated_resources_and_metadata_are_refreshed(self):
        new = RUFF
        unrelated = "AUTO-111111111111111111"
        hidden = "AUTO-222222222222222222"
        archived = "BMC-9999"
        marker = "fixture-text-must-not-persist"
        catalog = [{"id": EDITORIAL, "url": "https://example.com/prior"},
                   {"id": hidden, "url": None}, {"id": archived, "url": None}]
        raw = upstream([
            {"id": new, "section": "prog", "title": "future/project", "review_state": "checked",
             "summary": marker, "prompt": marker, "details": marker, "urls": ["https://example.com/secret"],
             "route_matches": [{"task": "study", "why": marker}, {"task": marker}]},
            {"id": unrelated, "title": "Uncurated active resource", "review_state": "checked"},
            {"id": hidden, "title": "Awaiting review", "review_state": "needs_review"},
            {"id": archived, "title": "Archive", "archive_reason": "obsolete"},
            {"id": EDITORIAL, "title": "NumPy", "urls": ["https://example.com/new"]},
        ])
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            cache = Path(folder) / "cache.json"
            with patch.object(bridge, "download", return_value=bridge.canonical(raw)), patch.object(bridge, "CACHE", cache):
                snapshot, state, problems = bridge.choose_snapshot(catalog, refresh=True)
                self.assertEqual((state, problems), ("refreshed", {}))
                self.assertEqual(bridge.load_projection(cache, catalog), snapshot)
            saved = cache.read_text(encoding="utf-8")
            for omitted in (marker, "example.com", hidden, archived, unrelated):
                self.assertNotIn(omitted, saved)
        row, = bridge.directory(snapshot, "future")
        self.assertEqual(row["id"], new)
        self.assertEqual(row["topics"], ["code", "study"])
        self.assertEqual(row["url"], bridge.card_link(new))
        self.assertEqual(snapshot["editorial"], [])
        self.assertEqual(bridge.directory(snapshot, EDITORIAL)[0]["tier"], "reference")

    def test_unsafe_labels_use_id(self):
        for title in ("/home/reader", "Z:" + "\\private", "https:" + "//example.com/a",
                      "a@b.invalid", "text\nsecret", "a" * 91, "sk" + "_example"):
            with self.subTest(title=title):
                self.assertEqual(bridge.safe_title(title, EDITORIAL), f"Карточка {EDITORIAL}")
        self.assertEqual(bridge.safe_title("astral-sh/ruff", RUFF), "astral-sh/ruff")

    def test_invalid_upstream_schema_and_links(self):
        fixture = upstream([{"id": EDITORIAL}])
        fixture["tasks"][0]["steps"][0]["resources"] = ["BMC-9999"]
        with self.assertRaises(ValueError):
            bridge.project(bridge.canonical(fixture), CATALOG, NOW)
        fixture["schema"] = 3
        with self.assertRaises(ValueError):
            bridge.project(bridge.canonical(fixture), CATALOG, NOW)

    def test_corrupt_cache_and_offline_refresh_fall_back(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            cache = Path(folder) / "cache.json"
            invalid = bridge.load_projection(bridge.SNAPSHOT, CATALOG)
            invalid["resources"][0]["title"] += " changed"
            cache.write_bytes(bridge.canonical(invalid))
            with patch.object(bridge, "CACHE", cache), patch.object(bridge, "download", side_effect=TimeoutError):
                _, state, problems = bridge.choose_snapshot(CATALOG, refresh=True)
                self.assertEqual(state, "bundled")
                self.assertEqual(problems, {"refresh": "TimeoutError", "cached": "ValueError"})

    def test_sync_failure_preserves_cache(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as folder:
            directory = Path(folder)
            cache = directory / "cache.json"
            cache.write_bytes(b"old")
            fixture = upstream([{"id": EDITORIAL}])
            with patch.object(bridge, "download", return_value=bridge.canonical(fixture)), \
                 patch.object(bridge.os, "replace", side_effect=PermissionError):
                with self.assertRaises(PermissionError):
                    bridge.sync(cache, CATALOG)
            self.assertEqual(cache.read_bytes(), b"old")
            self.assertEqual(list(directory.iterdir()), [cache])

    def test_profiles_and_navigation(self):
        roles = {"workbench-explorer", "workbench-reviewer"}
        for folder, extension in ((".codex/agents", ".toml"), (".gemini/agents", ".md"), (".agents/agents", ".md")):
            paths = sorted((ROOT / folder).glob("*" + extension))
            self.assertEqual({path.stem for path in paths}, roles)
            for path in paths:
                profile = path.read_text(encoding="utf-8")
                self.assertIn("docs/ROLES.md", profile)
                if extension == ".toml" and sys.version_info >= (3, 11):
                    import tomllib
                    self.assertEqual(tomllib.loads(profile)["name"], path.stem)
                else:
                    self.assertRegex(profile, rf'(?m)^name\s*[:=]\s*"?{path.stem}"?$')
        methods = studio.load_methods()
        self.assertEqual(len(methods), 7)
        skill_paths = sorted((ROOT / ".agents/skills").glob("*/SKILL.md"))
        self.assertEqual({path.parent.name for path in skill_paths}, {method["skill"] for method in methods})
        for path in [ROOT / "README.md", *skill_paths, *(ROOT / "docs").glob("*.md")]:
            for link in re.findall(r"\]\(([^)\s]+)\)", path.read_text(encoding="utf-8")):
                if "://" not in link and not link.startswith("#"):
                    self.assertTrue((path.parent / link.split("#")[0]).exists(), (path.name, link))

    def test_cli_in_separate_copy_without_site_packages(self):
        paths = ("tools", "registry", ".agents")
        with tempfile.TemporaryDirectory(dir=ROOT, prefix="clean-copy-") as folder:
            copy = Path(folder) / "Копия с пробелом"
            copy.mkdir()
            for path in paths:
                shutil.copytree(ROOT / path, copy / path, ignore=shutil.ignore_patterns("__pycache__"))
            checks = (
                ("agent_context.py", ["status"], "state", "bundled"),
                ("agent_context.py", ["query", "Научи меня читать numpy broadcasting"], "primary", "learning"),
                ("agent_context.py", ["catalog", "Ruff"], "state", "bundled"),
                ("agent_context.py", ["doctor"], "session_capabilities", "check_in_current_session"),
                ("studio.py", ["plan", "Проверь изменения"], "primary", "review"),
            )
            for script, args, key, expected in checks:
                with self.subTest(command=args):
                    result = subprocess.run(
                        [sys.executable, "-B", "-E", "-s", "-S", "-X", "utf8", str(copy / "tools" / script), *args],
                        cwd=copy.parent, capture_output=True, encoding="utf-8", check=True, timeout=10,
                    )
                    self.assertEqual(json.loads(result.stdout)[key], expected)
            self.assertFalse((copy / ".workbench").exists())


if __name__ == "__main__":
    unittest.main()
