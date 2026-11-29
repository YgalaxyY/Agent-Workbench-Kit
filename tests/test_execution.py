import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import agent_context
import workbench
from workbench_tools import ToolError, broadcasting


def item(ref="S1:1"):
    return {"claim": "Данное подтверждается источником.", "refs": [ref]}


def draft(ref="S1:1"):
    return {"summary": "Готовый вывод.", "items": [item(ref)]}


def review(verdict):
    return {"verdict": verdict, "reason": "Сверено с исходником.", "items": [item()]}


class WorkbenchExecutionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.workspace = Path(temporary.name).resolve()
        self.file = self.workspace / "requirement.txt"
        self.file.write_text("Первая полная строка.\n\nТретья строка.\n", encoding="utf-8")
        self.plan = workbench.plan("Проведи ревью требования", bundled=True)

    def run_with(self, complete):
        return workbench.execute(self.plan, self.workspace, ["requirement.txt"], complete, "test-model")

    def test_parallel_roles_and_review_receive_same_evidence(self):
        barrier = threading.Barrier(2, timeout=2)
        def complete(role, payload, schema):
            self.assertIn("S1:1 Первая полная строка.", payload["sources"][0]["lines"])
            if role in {"explore", "draft"}:
                self.assertNotIn("observations", payload)
                self.assertNotIn("proposal", payload)
                barrier.wait()
                return draft()
            self.assertIn("observations", payload)
            self.assertIn("proposal", payload)
            return review("accept")

        before = self.file.read_bytes()
        report = self.run_with(complete)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual([stage["role"] for stage in report["stages"]], ["explore", "draft", "review"])
        self.assertEqual(report["evidence"]["S1:1"]["text"], "Первая полная строка.")
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(report["plan"]["collection"]["state"], "bundled")

    def test_missing_and_empty_source_lines_cannot_pass(self):
        for ref in ("S1:99", "S1:2", "S2:1", {"line": 1}):
            with self.subTest(ref=ref):
                checker = Mock(return_value=draft(ref))
                report = self.run_with(checker)
                self.assertEqual(report["status"], "blocked")
                self.assertNotIn("result", report)
                self.assertEqual({call.args[0] for call in checker.call_args_list}, {"explore","draft"})

    def test_one_revision_then_block(self):
        def complete(role, payload, schema):
            return review("revise") if role == "review" else draft()

        report = self.run_with(complete)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual([s["role"] for s in report["stages"]], ["explore", "draft", "review", "draft", "review"])

    def test_revision_can_pass_second_review(self):
        verdicts = iter(("revise", "accept"))
        def complete(role, payload, schema):
            if role == "review":
                return review(next(verdicts))
            if "review" in payload:
                self.assertEqual(payload["review"]["verdict"], "revise")
                return {"summary": "Исправленный вывод.", "items": [item()]}
            return draft()
        report = self.run_with(complete)
        self.assertEqual(report["status"], "accepted")
        self.assertEqual(report["result"]["summary"], "Исправленный вывод.")

    def test_workspace_escape_is_rejected(self):
        with tempfile.TemporaryDirectory() as outside:
            outside = Path(outside).resolve()
            file = outside / "outside.txt"
            file.write_text("outside", encoding="utf-8")
            relative = "../" + outside.name + "/outside.txt"
            for candidate in (str(file),relative):
                with self.subTest(file=candidate):
                    with self.assertRaises(workbench.WorkbenchError):
                        workbench.read_sources(self.workspace, [candidate])

    def test_endpoint_stays_on_loopback(self):
        for url in ("https://example.com/v1", "http://localhost:8080/v1",
                    "http://user@127.0.0.1:8080/v1", "http://127.0.0.1:8080/v1?redirect=x"):
            with self.subTest(url=url), self.assertRaises(workbench.WorkbenchError):
                workbench.local_endpoint(url)
        self.assertEqual(workbench.local_endpoint("http://[::1]:8080/v1"), "http://[::1]:8080/v1/chat/completions")

    def test_model_redirect_is_not_followed(self):
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.path)
                self.send_response(307)
                self.send_header("Location", "/should-not-receive-request")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1",0),Handler) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                api = workbench.LocalModel(f"http://127.0.0.1:{server.server_port}/v1","test",2)
                with self.assertRaises(workbench.WorkbenchError):
                    api("explore", {"private":"local fixture"}, workbench.DRAFT)
                self.assertEqual(seen,["/v1/chat/completions"])
            finally:
                server.shutdown()
                worker.join(timeout=2)

    def test_tool_evidence_passed_without_replacing_actual_observations(self):
        self.plan["tool"] = "broadcasting"
        arguments = {"pairs": [{"a":[3,1],"b":[1,4]}]}
        results = [{"a":[3,1],"b":[1,4],"shape":[3,4]}]
        def complete(role,payload,schema):
            if role=="select_tool":
                return arguments
            self.assertIn('"shape": [3, 4]',payload["tool_observations"][0])
            return review("accept") if role=="review" else draft("T1:1")
        with patch.object(workbench,"broadcasting", return_value=results) as tool:
            report = self.run_with(complete)
            tool.assert_called_once_with(arguments)
        self.assertEqual(report["status"],"accepted")
        self.assertEqual(report["stages"][0]["observed"],results)
        self.assertEqual(report["evidence"]["T1:1"]["path"],"tool:numpy.broadcast_shapes")

    def test_tool_argument_validation_blocks_before_import(self):
        for bad in (True,-1,10001,3.0,"3"):
            with self.subTest(dimension=bad), self.assertRaises(ToolError):
                broadcasting({"pairs":[{"a":[bad],"b":[1]}]})

    def test_saved_receipt_detects_source_changes(self):
        def complete(role, payload, schema):
            return review("accept") if role == "review" else draft()
        report = self.run_with(complete)
        self.assertTrue(workbench.verify_receipt(report,self.workspace)["verified"])
        self.file.write_text("Строка изменилась.\n",encoding="utf-8")
        with self.assertRaisesRegex(workbench.WorkbenchError,"Файлы изменились"):
            workbench.verify_receipt(report,self.workspace)

    def test_saved_tool_output_is_checked_again(self):
        self.plan["tool"]="broadcasting"
        pairs = {"pairs":[{"a":[3,1],"b":[1,4]}]}
        def complete(role,payload,schema):
            if role=="select_tool":
                return pairs
            return review("accept") if role=="review" else draft("T1:1")
        correct = [{"a":[3,1],"b":[1,4],"shape":[3,4]}]
        with patch.object(workbench,"broadcasting",return_value=correct):
            report = self.run_with(complete)
            self.assertTrue(workbench.verify_receipt(report,self.workspace)["verified"])
            report["stages"][0]["observed"] = [{"a":[3,1],"b":[1,4],"shape":[4,3]}]
            with self.assertRaisesRegex(workbench.WorkbenchError,"другой результат"):
                workbench.verify_receipt(report,self.workspace)

    def test_catalog_query_reports_unavailable(self):
        with patch.object(agent_context,"choose_snapshot",return_value=(None,"unavailable",{})), \
             patch.object(sys,"argv",["agent_context","query","Проверь источники"]), \
             contextlib.redirect_stdout(StringIO()):
            self.assertEqual(agent_context.main(),2)


if __name__ == "__main__":
    unittest.main()
