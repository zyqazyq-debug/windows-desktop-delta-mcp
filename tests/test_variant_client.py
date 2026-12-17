"""Exercise the shipped PowerShell client over loopback without opening a desktop."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from uuid import uuid4


SCRIPT = Path(__file__).resolve().parents[1] / "examples" / "Invoke-DesktopRecipe.ps1"
RECIPE = "e" * 64
PAGE = "a" * 24


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell"), "requires Windows PowerShell")
class VariantClientTests(unittest.TestCase):
    def call(self, responses, *args, want_error=False, window=True, request=True, endpoint=None):
        calls = []
        paths = []

        class Endpoint(BaseHTTPRequestHandler):
            def do_POST(self):
                paths.append(self.path)
                msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if msg["method"] == "initialize":
                    result = {"protocolVersion": "2025-06-18"}
                elif msg["method"] == "notifications/initialized":
                    self.send_response(202)
                    self.end_headers()
                    return
                else:
                    name = msg["params"]["name"]
                    calls.append((name, msg["params"]["arguments"]))
                    result = {"structuredContent": responses.get(name, {"status": "unexpected_call"})}
                body = json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()
            try:
                run = subprocess.run(
                    ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                     str(SCRIPT), "-Port", str(server.server_port), "-AsJson",
                     *(["-RequestId", str(uuid4())] if request else []),
                     *(["-ProcessId", "42", "-WindowHandle", "123"] if window else []), *args],
                    capture_output=True, timeout=25, creationflags=subprocess.CREATE_NO_WINDOW,
                )
            finally:
                server.shutdown()
                worker.join()
        if endpoint and not want_error:
            self.assertEqual(set(paths), {endpoint})
        if want_error:
            self.assertNotEqual(run.returncode, 0)
            return calls, None
        self.assertEqual(run.returncode, 0, run.stderr)
        return calls, json.loads(run.stdout)

    def test_map_queries_are_explicit_read_only_and_draft_limits_are_checked(self):
        opts = {"window": False, "request": False, "endpoint": "/read-only/mcp"}
        token = "c" * 32
        common = ["-MapAppId", RECIPE, "-MapId", token]
        rows = {"offset": 0, "limit": 20, "app_id": RECIPE, "map_id": token}
        self.assertEqual(self.call({}, "-ListMaps", "-Offset", "2", **opts)[0],
                         [("list_page_maps", {"offset": 2, "limit": 20})])
        self.assertEqual(self.call({}, *common, **opts)[0], [("read_page_map", rows)])
        self.assertEqual(self.call({}, *common, "-PageId", PAGE, "-Review", "-IncludeLabels", **opts)[0],
                         [("read_page_map", {**rows, "page_id": PAGE, "review": True, "include_labels": True})])
        self.assertEqual(self.call({}, *common, "-Drafts", **opts)[0], [("read_workflow_candidates", rows)])
        self.assertFalse(self.call({}, *common, "-Drafts", "-Limit", "26", want_error=True, **opts)[0])
        self.assertFalse(self.call({}, *common, "-TasksOnly", want_error=True, **opts)[0])

    def test_fresh_selection_and_retry_keep_task_and_page_guards(self):
        selection = {"status": "matched", "page_id": PAGE, "recipe_id": RECIPE}
        first, _ = self.call({"read_recipes": {"status": "unknown_request"}, "select_recipe_variant": selection,
                              "run_recipe": {"status": "verified"}}, "-TaskKey", "orders.details")
        self.assertEqual([name for name, _ in first], ["read_recipes", "select_recipe_variant", "run_recipe"])
        original = {"status": "verified", "operation": "run", "recipe_id": RECIPE,
                    "variant_task_key": "orders.details", "variant_page_id": PAGE}
        retry, _ = self.call({"read_recipes": original, "run_recipe": {"status": "verified"}},
                             "-TaskKey", "orders.details")
        self.assertEqual([name for name, _ in retry], ["read_recipes", "run_recipe"])
        for calls in (first, retry):
            args = calls[-1][1]
            self.assertEqual(args["request_id"], calls[0][1]["request_id"])
            self.assertEqual((args["recipe_id"], args["variant_task_key"], args["variant_page_id"]),
                             (RECIPE, "orders.details", PAGE))

    def test_unknown_layout_or_conflicting_uuid_never_runs(self):
        calls, result = self.call({"read_recipes": {"status": "unknown_request"},
                                   "select_recipe_variant": {"status": "no_match"}}, "-TaskKey", "orders.details")
        self.assertEqual(result["status"], "no_match")
        self.assertEqual([name for name, _ in calls], ["read_recipes", "select_recipe_variant"])
        calls, _ = self.call({"read_recipes": {"status": "verified", "operation": "verify"}},
                             "-TaskKey", "orders.details", want_error=True)
        self.assertEqual([name for name, _ in calls], ["read_recipes"])

    def test_read_result_uses_only_read_tool_and_never_replays(self):
        calls, output = self.call({"read_recipe_output": {"status": "read", "fresh_read": True}}, "-ReadResult")
        self.assertTrue(output["fresh_read"])
        self.assertEqual([name for name, _ in calls], ["read_recipe_output"])
        self.assertNotIn("recipe_id", calls[0][1])

    def test_verification_and_registration_are_separate_operations(self):
        draft = {"app_id": RECIPE, "name": "订单查询", "steps": [
            {"op": "invoke", "target": {"role": "Button", "name": "查询"}, "page_id": PAGE}]}
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "order.json"
            source.write_text(json.dumps(draft, ensure_ascii=False), encoding="utf-8")
            calls, _ = self.call({"verify_recipe": {"status": "verified"}}, "-VerifyFile", str(source),
                                 "-VerifyPath", "a,b")
            self.assertEqual([name for name, _ in calls], ["verify_recipe"])
            self.assertEqual(calls[0][1]["recipe"], draft)
            self.assertEqual(calls[0][1]["verify_path"], ["a", "b"])
            source.write_text("{}", encoding="utf-8")
            self.assertFalse(self.call({}, "-VerifyFile", str(source), want_error=True)[0])
        calls, _ = self.call({"bind_recipe_variant": {"status": "bound"}}, "-BindTask", "lookup", window=False)
        self.assertEqual([name for name, _ in calls], ["bind_recipe_variant"])
        self.assertEqual(set(calls[0][1]), {"task_key", "verification_request_id"})

    def test_discovery_only_does_not_need_a_request_id_or_window(self):
        data = {"tasks": [{"name": "订单查询 / всё / résumé"}]}
        calls, output = self.call({"list_tasks": data}, "-ListTasks", "-Offset", "3",
                                  "-TasksOnly", window=False, request=False)
        self.assertEqual(calls, [("list_tasks", {"offset": 3, "limit": 20})])
        self.assertEqual(output, data)
        calls, _ = self.call({"task_windows": {"windows": []}}, "-FindTaskWindows", "lookup",
                             "-ProcessId", "32", window=False, request=False)
        self.assertEqual(calls, [("task_windows", {"task_key": "lookup", "pid": 32})])

    def test_task_only_endpoint_needs_one_request_and_no_definition(self):
        calls, result = self.call({"run_task": {"status": "verified"}}, "-TaskKey", "lookup", "-TasksOnly")
        self.assertEqual(result["status"], "verified")
        self.assertEqual([name for name, _ in calls], ["run_task"])
        self.assertEqual(calls[0][1]["task_key"], "lookup")
        self.assertNotIn("recipe_id", calls[0][1])
        calls, _ = self.call({"read_task_output": {"status": "read"}}, "-ReadResult", "-TasksOnly")
        self.assertEqual([name for name, _ in calls], ["read_task_output"])
