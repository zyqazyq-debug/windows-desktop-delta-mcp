"""Paired GUI HTTP tests use isolated profiles. No desktop tools are invoked."""
import os
import tempfile
from threading import Event
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from desktop_core.gui import connection_prompt
from desktop_core.i18n import LANGUAGES, catalog
from desktop_core.local_service import LocalService, http_app
from desktop_core.pairing import codex_config, headers, key_path, local_key
from desktop_core.recipe_activity import RecipeActivity


class PairingTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        env = patch.dict(os.environ, {"LOCALAPPDATA": root.name})
        env.start()
        self.addCleanup(env.stop)
        self.key = local_key(create=True)

    def test_pairing_persists_sealed_and_never_resets_on_error(self):
        self.assertEqual(local_key(create=True), self.key)
        self.assertNotIn(bytes.fromhex(self.key), key_path().read_bytes())
        self.assertNotIn(self.key.encode(), key_path().read_bytes())
        key_path().write_bytes(b"")
        with self.assertRaises(ValueError):
            local_key(create=True)
        self.assertEqual(key_path().read_bytes(), b"")

    def test_config_never_embeds_bearer(self):
        url = "http://127.0.0.1:17867/active/mcp"
        text = codex_config(url, executable=r"C:\Program Files\Delta\WindowsDesktopDelta.exe")
        self.assertNotIn(self.key, text)
        self.assertIn(url, text)
        self.assertIn("--http-headers", text)
        self.assertNotIn("--mcp", text)

    def test_missing_wrong_duplicate_and_stopped(self):
        stop = Event()
        app = http_app(17867, True, None, recipe_activity=RecipeActivity(stop), paired_key=self.key)
        with TestClient(app, base_url="http://127.0.0.1:17867") as client:
            for path in ("/mcp", "/active/mcp", "/read-only/mcp", "/tasks/mcp"):
                self.assertEqual(client.post(path).status_code, 401)
                self.assertEqual(client.post(path, headers={"Authorization": "Bearer incorrect"}).status_code, 401)
                duplicated = [("Authorization", headers()["Authorization"])] * 2
                self.assertEqual(client.post(path, headers=duplicated).status_code, 401)
            stop.set()
            self.assertEqual(client.post("/active/mcp", headers=headers()).status_code, 503)

    def test_instructions_follow_the_endpoint_even_on_a_full_server(self):
        app = http_app(17867, True, None, paired_key=self.key)
        with TestClient(app, base_url="http://127.0.0.1:17867") as client:
            for path, mode in (("/active/mcp", "act"), ("/read-only/mcp", "read"),
                               ("/tasks/mcp", "task"), ("/mcp", "act")):
                with self.subTest(path=path):
                    request = {"jsonrpc": "2.0", "method": "initialize", "id": 1,
                               "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "probe", "version": "1"}}}
                    response = client.post(path, json=request,
                                           headers={**headers(), "Accept": "application/json, text/event-stream"})
                    self.assertEqual(response.status_code, 200)
                    guide = response.json()["result"]["instructions"]
                    self.assertLessEqual(len(guide), 512)
                    self.assertNotIn(self.key, guide)
                    self.assertNotIn("http://", guide)
                    self.assertEqual("desktop_overview(context_only=true)" in guide, mode != "task")
                    self.assertEqual("run_task" in guide, mode == "task")
                    self.assertEqual("read_task_status" in guide, mode == "task")
                    self.assertEqual("verify_recipe" in guide, mode == "act")
                    self.assertEqual("status=matched" in guide, mode == "act")
                    self.assertEqual("Read only" in guide, mode == "read")

    def test_localized_paired_prompts_do_not_repeat_connection_setup(self):
        for lang in LANGUAGES:
            strings = catalog(lang)
            for actions, tasks in ((False, False), (True, False), (False, True)):
                with self.subTest(lang=lang, actions=actions, tasks=tasks):
                    service = LocalService(17867, actions, tasks_only=tasks, paired=True)
                    prompt = connection_prompt(strings, service, paired=True)
                    self.assertTrue(prompt.startswith(strings["pairing_note"]))
                    self.assertNotIn(service.url, prompt)
                    self.assertNotIn("Streamable HTTP", prompt)
                    self.assertIn("windows-desktop-delta", prompt)
                    self.assertEqual("run_task" in prompt, tasks)
                    self.assertEqual("desktop_overview" in prompt, not tasks)
                    self.assertEqual("since_version" in prompt, not tasks)
                    self.assertEqual("status=matched" in prompt, actions)
                    plain = LocalService(17867, actions, tasks_only=tasks)
                    setup = connection_prompt(strings, plain)
                    self.assertEqual(setup.count(plain.url), 1)
                    self.assertIn("Streamable HTTP", setup)

    @unittest.skipUnless(os.environ.get("DELTA_TEST_GUI") == "1", "requires a designated Windows UI test session")
    def test_stop_switch_restart_on_the_same_paired_gui(self):
        from contextlib import closing
        from http.client import HTTPConnection
        import json
        import socket
        import time
        import tkinter as tk
        from desktop_core.gui import ServiceWindow
        from desktop_core.settings import read_setting

        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        root = tk.Tk()
        ui = ServiceWindow(root, port, paired=True)
        errors = []
        root.report_callback_exception = lambda t, e, b: errors.append(t.__name__)

        def wait(state):
            deadline = time.monotonic() + 15
            while ui.last_state != state and time.monotonic() < deadline and not errors:
                root.update()
                time.sleep(.02)
            self.assertEqual(errors, [])
            self.assertEqual(ui.last_state, state)

        try:
            for i, count in ((0, 22), (2, 29), (1, 5), (0, 22)):
                if ui.last_state == "stopped":
                    ui.access_box.current(i)
                    ui.access_box.event_generate("<<ComboboxSelected>>")
                    self.assertEqual(read_setting("allow-actions"), ("0", "tasks", "1")[i])
                    ui.toggle.invoke()
                wait("ready")
                self.assertTrue(ui.access_box.instate(["disabled"]))
                self.assertEqual(ui.address.get(), f"http://127.0.0.1:{port}/active/mcp")
                self.assertEqual(local_key(), self.key)
                with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as conn:
                    body = {"jsonrpc": "2.0", "method": "tools/list", "id": 1, "params": {}}
                    conn.request("POST", "/active/mcp", json.dumps(body),
                                 {**headers(), "Content-Type": "application/json",
                                  "Accept": "application/json, text/event-stream"})
                    reply = conn.getresponse()
                    self.assertEqual(reply.status, 200)
                    tools = {t["name"] for t in json.loads(reply.read())["result"]["tools"]}
                self.assertEqual(len(tools), count)
                self.assertEqual("verify_recipe" in tools, i == 2)
                self.assertEqual("run_task" in tools, i == 1)
                self.assertEqual("run_task" in ui.prompt_box.get("1.0", "end"), i == 1)
                ui.toggle.invoke()
                wait("stopped")
                self.assertEqual(ui.address.get(), "")
                self.assertTrue(ui.access_box.instate(["!disabled"]))
                with self.assertRaises(ConnectionRefusedError):
                    with socket.create_connection(("127.0.0.1", port), timeout=3):
                        self.fail("Listener still accepting connections")
        finally:
            if ui.running():
                ui.service.stop()
                ui.service.thread.join(timeout=8)
            ui.close()

    def test_active_route_inherits_exact_access(self):
        for actions, tasks, number in ((False, False, 22), (False, True, 5), (True, False, 29)):
            with self.subTest(actions=actions, tasks=tasks):
                app = http_app(17867, actions, None, tasks_only=tasks, paired_key=self.key)
                with TestClient(app, base_url="http://127.0.0.1:17867") as client:
                    request = {"jsonrpc": "2.0", "method": "tools/list", "params": {}, "id": 1}
                    response = client.post("/active/mcp", json=request,
                                           headers={**headers(), "Accept": "application/json, text/event-stream"})
                    self.assertEqual(response.status_code, 200)
                    tools = {t["name"] for t in response.json()["result"]["tools"]}
                    self.assertEqual(len(tools), number)
                    self.assertEqual("act" in tools, actions)
                    self.assertEqual("run_task" in tools, tasks)
                    self.assertEqual("desktop_overview" in tools, not tasks)
