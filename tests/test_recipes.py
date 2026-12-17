from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from pydantic import ValidationError

from desktop_core.models import Element
from desktop_core.recipe_desktop import DesktopSession, Dispatch, Review, resolve
from desktop_core.recipe_spec import Recipe, Target
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


PAGE, APP = "1" * 24, "a" * 64


def field(key, role="Button", caption="Save", parent=None):
    return Element(key, role, caption, (0, 0, 5, 5), "uia", parent_id=parent, text_source="control_name")


class Desktop:
    app_id = APP
    current_page = PAGE

    def __init__(self):
        self.node = field("field")
        self.clicks = 0
        self.on_dispatch = lambda: None

    def snapshot(self, _hwnd, _provider):
        return None, None, self.current_page

    def target(self, *args, **kwargs):
        return None, None, self.node

    def dispatch(self, *args):
        self.clicks += 1
        self.on_dispatch()
        ticket = Dispatch()
        ticket.done.set()
        return ticket


class RecipeTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.root = Path(temp.name)
        self.addCleanup(temp.cleanup)
        self.store = RecipeStore(self.root / "recipes.sqlite3")
        self.service = Recipes(self.store)
        self.desktop = Desktop()

        @contextmanager
        def session(_pid):
            yield self.desktop

        mock = patch("desktop_core.recipes.native_session", session)
        mock.start()
        self.addCleanup(mock.stop)
        self.recipe = Recipe.model_validate(
            {
                "name": "Save",
                "app_id": APP,
                "steps": [
                    {
                        "op": "invoke",
                        "page_id": PAGE,
                        "target": {"role": "Button", "name": "Save"},
                        "expect": {"kind": "file_sha256", "path_param": "dest", "sha256_param": "checksum"},
                    }
                ],
            }
        )
        self.dest = self.root / "private-sample-name.txt"
        self.parameters = {"dest": str(self.dest), "checksum": sha256(b"proof").hexdigest()}
        self.token = str(uuid4())

    def run_trial(self, token=None, params=None):
        return self.service._run(
            "verify",
            token or self.token,
            123,
            47,
            self.recipe,
            self.parameters if params is None else params,
            0,
        )

    def test_reading_empty_catalog_creates_no_files(self):
        self.assertEqual(self.store.read_recipes()["recipes"], [])
        self.assertEqual(self.store.read_recipes(request_id=self.token)["status"], "unknown_request")
        self.assertFalse(self.store.path.exists())

    def test_foreground_click_rechecks_the_actual_control_after_moving_the_pointer(self):
        from contextlib import ExitStack
        from desktop_core.windows import WindowsBackend

        node = field("target")
        wrapper = Mock()
        backend = object.__new__(WindowsBackend)
        backend.hwnd, backend.pid = 10, 20
        backend._wrappers = {node.id: wrapper}
        backend.desktop = Mock()
        backend.desktop.from_point.side_effect = [wrapper, wrapper, Mock()]
        with ExitStack() as ctx:
            ctx.enter_context(
                patch("desktop_core.mcp_server._geometry", return_value=((100, 100, 150, 150), 96))
            )
            ctx.enter_context(patch("win32gui.WindowFromPoint", return_value=99))
            ctx.enter_context(patch("win32gui.GetAncestor", return_value=10))
            ctx.enter_context(patch("win32api.GetAsyncKeyState", return_value=0))
            move = ctx.enter_context(patch("win32api.SetCursorPos"))
            send = ctx.enter_context(patch("desktop_core.windows_input.send_left_click"))
            perform = backend.prepare_foreground_click(node)
            with self.assertRaisesRegex(ValueError, "control_point_unavailable"):
                perform()
            move.assert_called_once_with((102, 102))
            send.assert_not_called()

    def test_authoring_waits_for_consistent_structure_after_partial_dialog_load(self):
        session = object.__new__(DesktopSession)
        views = [(1, None, "partial"), Review("provider_not_ready"), (1, None, PAGE), (1, None, PAGE)]
        with (
            patch.object(session, "snapshot", side_effect=views) as observe,
            patch("desktop_core.recipe_desktop.sleep"),
        ):
            self.assertEqual(session.stable_snapshot(1, "win32")[2], PAGE)
            self.assertEqual(observe.call_count, 4)

    @unittest.skipUnless(os.environ.get("DELTA_TEST_GUI") == "1", "requires a designated Windows UI test session")
    def test_recipe_browser_shows_saved_steps_and_checks_in_all_five_languages(self):
        import tkinter as tk
        from desktop_core.i18n import LANGUAGES, catalog
        from desktop_core.recipe_window import RecipeWindow

        self.desktop.on_dispatch = lambda: self.dest.write_bytes(b"proof")
        key = self.run_trial()["recipe_id"]
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        browser = RecipeWindow(root, catalog("en"), self.store)
        browser.window.withdraw()
        self.assertEqual(len(LANGUAGES), 5)
        for tag in LANGUAGES:
            with self.subTest(language=tag):
                labels = catalog(tag)
                browser.translate(labels)
                self.assertEqual(browser.window.title(), labels["recipes"])
                self.assertEqual(browser.tree.get_children(), (key,))
                browser.tree.focus(key)
                browser.expand(None)
                (child,) = browser.tree.get_children(key)
                self.assertIn(labels["recipe_ui"]["file_sha256"], browser.tree.item(child, "text"))
                browser.tree.selection_set(child)
                browser.select()
                self.assertTrue(browser.copy.instate(["!disabled"]))

    def test_success_survives_restart_without_storing_parameters(self):
        self.desktop.on_dispatch = lambda: self.dest.write_bytes(b"proof")
        first = self.run_trial()
        self.assertEqual(first["status"], "verified")
        self.service = Recipes(RecipeStore(self.store.path))
        self.assertTrue(self.run_trial()["existing_request"])
        changed = {**self.parameters, "checksum": "0" * 64}
        self.assertEqual(self.run_trial(params=changed)["status"], "request_conflict")
        self.assertEqual(self.desktop.clicks, 1)
        self.assertEqual(self.store.read_recipes()["recipes"][0]["recipe_id"], first["recipe_id"])
        db = sqlite3.connect(self.store.path)
        try:
            dumped = "\n".join(db.iterdump())
        finally:
            db.close()
        self.assertNotIn(self.dest.name, dumped)
        self.assertNotIn(self.parameters["checksum"], dumped)

    def test_late_file_can_verify_a_returned_dispatch_without_replaying(self):
        self.assertTrue(self.run_trial()["can_recheck_file"])
        self.assertEqual(self.run_trial()["status"], "needs_review")
        self.assertEqual(self.store.read_recipes()["recipes"], [])
        self.dest.write_bytes(b"proof")
        final = self.run_trial()
        self.assertTrue(final["reconciled"])
        self.assertEqual(final["status"], "verified")
        self.assertEqual(len(self.store.read_recipes()["recipes"]), 1)
        self.assertEqual(self.desktop.clicks, 1)

    def test_interrupted_final_call_never_promotes_an_unconfirmed_dispatch(self):
        class Crash(BaseException):
            pass

        def crash():
            raise Crash

        self.desktop.on_dispatch = crash
        with self.assertRaises(Crash):
            self.run_trial()
        self.service = Recipes(RecipeStore(self.store.path))
        self.dest.write_bytes(b"proof")
        self.assertEqual(self.run_trial()["status"], "result_observed")
        self.assertEqual(self.desktop.clicks, 1)
        self.assertEqual(self.store.read_recipes()["recipes"], [])

    def test_concurrent_request_dispatches_only_once(self):
        entered, release = Event(), Event()

        def delayed():
            entered.set()
            release.wait(3)
            self.dest.write_bytes(b"proof")

        self.desktop.on_dispatch = delayed
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(self.run_trial)
            self.assertTrue(entered.wait(2))
            try:
                self.assertEqual(self.run_trial()["status"], "busy")
            finally:
                release.set()
            self.assertEqual(first.result()["status"], "verified")
        self.assertTrue(self.run_trial()["existing_request"])
        self.assertEqual(self.desktop.clicks, 1)

    def test_preexisting_result_and_shifted_page_never_execute(self):
        self.dest.write_bytes(b"proof")
        self.assertEqual(self.run_trial()["status"], "already_satisfied")
        self.desktop.current_page = "2" * 24
        self.assertEqual(self.run_trial(str(uuid4()))["reason"], "page_changed")
        self.desktop.app_id = "b" * 64
        self.assertEqual(self.run_trial(str(uuid4()))["reason"], "application_mismatch")
        self.assertEqual(self.desktop.clicks, 0)
        self.assertEqual(self.store.read_recipes()["recipes"], [])

    def test_selector_requires_a_unique_unprotected_match_in_its_branch(self):
        one, two = field("toolbar", "ToolBar", "Tools"), field("other", "Group", "More")
        a, b = field("a", parent=one.id), field("b", parent=two.id)
        nodes = [one, two, a, b]
        target = Target(role="Button", name="save")
        with self.assertRaises(Review) as ctx:
            resolve(nodes, target)
        self.assertEqual((ctx.exception.reason, ctx.exception.count), ("ambiguous_control", 2))
        target = Target(role="Button", name="save", within={"role": "ToolBar", "name": "Tools"})
        self.assertIs(resolve(nodes, target), a)
        a.locator["protected"] = True
        self.assertIsNone(resolve(nodes, target))

    def test_invalid_definition_or_arguments_cannot_start_actions(self):
        raw = self.recipe.model_dump()
        raw["steps"].append(raw["steps"][0].copy())
        with self.assertRaises(ValidationError):
            Recipe.model_validate(raw)
        with self.assertRaises(ValidationError):
            Target(role="Button", hwnd=42)
        with self.assertRaises(ValueError):
            self.run_trial(params={"unexpected": "value"})
        self.assertFalse(self.store.path.exists())
