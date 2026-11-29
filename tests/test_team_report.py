from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import team_report
import team_run


class ReportExportTest(unittest.TestCase):
    def setUp(self):
        self.source = ROOT / "examples/ticket-review/replay-report.json"

    def test_export_command_preserves_attempts_and_refuses_to_overwrite(self):
        with TemporaryDirectory() as folder, redirect_stdout(StringIO()):
            output = Path(folder) / "out/report.html"
            args = ["report", str(self.source), "--out", str(output)]
            self.assertEqual(team_run.main(args), 0)
            html = output.read_text(encoding="utf-8")
            self.assertIn("<dt>Отклонённый ответ</dt><dd>5</dd>", html)
            self.assertIn("<dt>В журнале</dt><dd>1</dd>", html)
            self.assertIn("<dt>Повторный ответ</dt><dd>1</dd>", html)
            with patch("sys.stderr", StringIO()):
                self.assertEqual(team_run.main(args), 2)
            self.assertEqual(output.read_text(encoding="utf-8"), html)

    def test_legacy_run_without_attempts_exports(self):
        path = ROOT / "examples/catalog-release/team-run.json"
        html = team_report.render(json.loads(path.read_text(encoding="utf-8")))
        self.assertIn("Инженер API-контракта", html)
        self.assertIn("Журнал проверок", html)
        self.assertNotIn('id="audit-heading"', html)

    def test_task_and_model_data_are_escaped(self):
        run = json.loads(self.source.read_text(encoding="utf-8"))
        injected = '</pre><script>alert("demo")</script>'
        run["task"] = injected
        run["checks"][0]["observed"] = injected
        run["stages"][1]["attempts"][0]["response"] = {"text": injected}
        html = team_report.render(run)
        self.assertNotIn("<script>", html)
        self.assertEqual(html.count("&lt;script&gt;"), 3)

    def test_blocked_retry_keeps_both_attempts(self):
        run = json.loads(self.source.read_text(encoding="utf-8"))
        run["status"] = "blocked"
        qa = run["stages"][1]
        qa["status"] = "blocked"
        qa["attempts"][1]["status"] = "rejected"
        qa["attempts"][1]["response"]["facts"]["issued_tickets"] = 4
        html = team_report.render(run)
        self.assertIn("Заблокирован", html)
        self.assertIn('<div class="neutral"><dt>Повторный ответ</dt><dd>4</dd>', html)


if __name__ == "__main__":
    unittest.main()
