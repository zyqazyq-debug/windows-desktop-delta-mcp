import asyncio
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.gui import connection_commands
from desktop_core.mcp_server import create_server
from desktop_core.recipe_desktop import Dispatch
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes
from desktop_core.task_runner import TaskRunner


APP, PAGE = "c"*64, "8"*24


class TaskRunnerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RecipeStore(Path(temp.name) / "recipes.sqlite3")
        self.executor = Recipes(self.store)
        self.runner = TaskRunner(self.executor)
        self.desktop = Mock(app_id=APP)
        self.desktop.stable_snapshot.return_value = self.desktop.snapshot.return_value = (8, None, PAGE)
        self.desktop.target.return_value = (8, None, Mock(id="q"))
        ticket = Dispatch()
        ticket.done.set()
        self.desktop.dispatch.return_value = ticket
        p = patch("desktop_core.recipes.native_session", return_value=nullcontext(self.desktop))
        self.session = p.start()
        self.addCleanup(p.stop)
        self.recipe = Recipe.model_validate({"app_id": APP, "name": "Find", "steps": [
            {"op": "set_text", "page_id": PAGE, "value_param": "input1",
             "target": {"role": "Edit", "automation_id": "q"}},
        ]})
        self.params = {"input1": "VALUE1"}
        self.verification = str(uuid4())

    def teach(self):
        self.executor._run("verify", self.verification, 8, 4, self.recipe, self.params, 0)
        self.store.bind_recipe_variant("find", self.verification)

    def run_task(self, key, name="find", params=None, provider="uia"):
        return asyncio.run(self.runner.run_task(name, key, 8, 4, params or self.params, provider))

    def test_two_access_scopes_are_disjoint_and_action_tools_explicit(self):
        tools = asyncio.run(create_server(tasks_only=True).list_tools())
        self.assertEqual({tool.name for tool in tools}, {
            "list_tasks", "task_windows", "read_task_status", "read_task_output", "run_task"})
        self.assertEqual({tool.name for tool in tools if not tool.annotations.readOnlyHint}, {"run_task"})
        tools = asyncio.run(create_server(read_only=True).list_tools())
        self.assertTrue(all(tool.annotations.readOnlyHint for tool in tools))
        self.assertNotIn("run_task", [t.name for t in tools])
        with self.assertRaises(ValueError):
            create_server(tasks_only=True, read_only=True)
        url = "http://127.0.0.1:17867/tasks/mcp"
        commands = connection_commands(url, False, "Delta.exe", tasks_only=True)
        self.assertTrue(commands["claude_stdio"].endswith("--mcp --tasks-only"))
        self.assertTrue(commands["cli"].endswith("/tasks/mcp"))

    def test_bound_only_and_original_uuid_never_reselects_after_layout_change(self):
        self.teach()
        listing = self.runner.list_tasks()["tasks"]
        self.assertEqual(listing[0]["required"], ["input1"])
        self.assertNotIn("VALUE1", str(listing))
        self.assertNotIn("target", str(listing))
        self.assertEqual(self.runner.read_task_status(self.verification)["status"], "unknown_request")
        self.assertEqual(self.run_task(self.verification)["status"], "request_conflict")
        uid = str(uuid4())
        first = self.run_task(uid)
        self.assertEqual(first["status"], "verified")
        self.session.reset_mock()
        self.desktop.stable_snapshot.return_value = (8, None, "b"*24)
        self.assertEqual(self.run_task(uid), {**first, "existing_request": True})
        self.assertEqual(self.run_task(uid, "other")["status"], "request_conflict")
        self.assertEqual(self.run_task(uid, params={"input1": "other"})["status"], "request_conflict")
        self.assertEqual(self.run_task(uid, provider="win32")["status"], "request_conflict")
        self.session.assert_not_called()
        self.assertEqual(self.run_task(str(uuid4()))["status"], "no_match")
        self.assertEqual(self.desktop.dispatch.call_count, 2)

    def test_recovery_requires_a_verified_task_with_original_parameters(self):
        app = self.recipe.model_dump(exclude_none=True)
        app["steps"].append({"op": "read_fields", "page_id": PAGE,
                             "plan": {"fields": [{"key": "id", "target": {"role": "Edit", "automation_id": "q"},
                                                  "equals_param": "input1"}]}})
        self.recipe = Recipe.model_validate(app)
        uid = str(uuid4())
        with patch("desktop_core.recipes.stable_read", return_value={"fields": {"id": "VALUE1"}}):
            self.teach()
            first = self.run_task(uid)
        self.assertIn("output", first)
        self.assertEqual(self.run_task(uid)["next_action"], "read_task_output")
        before = self.store.path.read_bytes()
        with patch("desktop_core.recipes.read_fields", return_value={"status": "read"}) as read:
            self.runner.read_task_output(self.verification, 8, 4, self.params)
            self.runner.read_task_output(uid, 8, 4, {"input1": "other"})
            read.assert_not_called()
            result = self.runner.read_task_output(uid, 8, 4, self.params)
            self.assertTrue(result["fresh_read"])
            read.assert_called_once()
        self.assertNotIn(b"VALUE1", before)
        self.assertEqual(before, self.store.path.read_bytes())

    def test_compact_runner_never_observes_an_unregistered_app_or_provider(self):
        self.teach()
        self.session.reset_mock()
        self.desktop.stable_snapshot.reset_mock()
        no_match = {"status": "no_match", "next_action": "review_recipe"}
        self.assertEqual(self.run_task(str(uuid4()), name="unknown"), no_match)
        self.assertEqual(self.run_task(str(uuid4()), provider="win32"), no_match)
        self.session.assert_not_called()
        self.desktop.app_id = "7" * 64
        self.assertEqual(self.run_task(str(uuid4())), no_match)
        self.desktop.stable_snapshot.assert_not_called()
        self.assertEqual(self.desktop.dispatch.call_count, 1)

    def test_invalid_local_definition_cannot_be_replayed_or_listed_as_usable(self):
        self.teach()
        binding = self.store.list_bindings()[0][0]
        self.session.reset_mock()
        with self.store.connection(write=True) as db:
            db.execute("UPDATE recipes SET definition='not json'")
        self.assertIsNone(self.store.load(binding["recipe_id"]))
        self.assertEqual(self.store.read_recipes(recipe_id=binding["recipe_id"])["status"], "recipe_missing")
        self.assertEqual(self.store.bind_recipe_variant("other", self.verification)["status"], "not_verified")
        self.assertEqual(self.runner.list_tasks()["tasks"], [])
        self.session.assert_not_called()

    def test_window_discovery_checks_registration_visibility_pid_and_process_reuse(self):
        self.teach()
        owners = {21: 101, 22: 102, 23: 101, 24: 101}

        def enumerate_windows(collect, context):
            for hwnd in owners:
                collect(hwnd, context)

        def process(hwnd):
            value = owners[hwnd]
            if hwnd == 24:
                owners[hwnd] += 1
            return 0, value

        with (patch("win32gui.EnumWindows", side_effect=enumerate_windows),
              patch("win32gui.IsWindowVisible", side_effect=lambda hwnd: hwnd != 23),
              patch("win32gui.IsWindowEnabled", return_value=True),
              patch("win32gui.GetForegroundWindow", return_value=21),
              patch("win32gui.GetWindow", return_value=0),
              patch("win32gui.IsIconic", return_value=False),
              patch("win32process.GetWindowThreadProcessId", side_effect=process),
              patch("win32api.OpenProcess", side_effect=lambda _rights, _inherit, pid: Mock(pid=pid)) as opened,
              patch("desktop_core.map_observer.application_key", side_effect=lambda h: APP if h.pid == 101 else "-"),
              patch("win32gui.GetWindowText", side_effect=AssertionError("titles should not be fetched"))):
            self.assertEqual(self.runner.task_windows("unknown"), {"windows": []})
            opened.assert_not_called()
            key = self.runner.list_tasks()["tasks"][0]["task_key"]
            rows = self.runner.task_windows(key)["windows"]
            self.assertEqual(rows, [{"hwnd": 21, "pid": 101, "app_id": APP, "foreground": True,
                                     "enabled": True, "owned": False, "minimized": False}])
            self.assertEqual(opened.call_count, 2)
            self.assertEqual(self.runner.task_windows(key, pid=500)["windows"], [])
            self.assertEqual(opened.call_count, 2)
