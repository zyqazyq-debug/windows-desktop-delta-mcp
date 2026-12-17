"""Desktop UI controls are exercised only on a designated Windows test desktop."""

from contextlib import nullcontext
import json
import os
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.gui import ServiceWindow
from desktop_core.i18n import LANGUAGES, catalog
from desktop_core.models import Element, Observation
from desktop_core.page_map import structure
from desktop_core.recipe_activity import RecipeActivity
from desktop_core.recipe_desktop import Dispatch
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes
from desktop_core.recipe_window import _step_label
from examples.run_query_smoke import query_recipe


APP, PAGE = "b"*64, "1"*24


class TaskConsoleTests(unittest.TestCase):
    def test_all_translations_cover_rules_prompts_and_arguments(self):
        from string import Formatter
        baseline = catalog("en")
        example = query_recipe(APP, dict(zip(
            ("home", "one", "multi", "upgraded", "prompt", "empty", "loading"),
            [str(i)*24 for i in range(1, 8)])))
        def keys(obj):
            return {k: keys(v) if isinstance(v, dict) else
                    sorted(n for _, n, _, _ in Formatter().parse(v) if n) for k, v in obj.items()}
        self.assertEqual(set(LANGUAGES), {"en", "fr", "ru", "zh-CN", "zh-TW"})
        for tag in LANGUAGES:
            strings = catalog(tag)
            self.assertEqual(keys(baseline), keys(strings))
            self.assertIn("run_task", strings["task_prompt"].format(url="http://localhost/tasks/mcp"))
            for i, step in enumerate(example["steps"], 1):
                self.assertTrue(_step_label(i, step, strings["recipe_ui"]).startswith(str(i)))

    @unittest.skipUnless(os.environ.get("DELTA_TEST_GUI") == "1", "requires a designated Windows UI test session")
    def test_gui_live_console(self):
        import tkinter as tk
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}):
            root = tk.Tk()
            errors = []
            root.report_callback_exception = lambda t, e, b: errors.append((t.__name__, str(e)))
            try:
                with patch.object(ServiceWindow, "start"), patch.object(ServiceWindow, "refresh"), \
                        patch("desktop_core.map_window.processes", return_value=[]):
                    ui = ServiceWindow(root, 17867)
                    ui.service = SimpleNamespace(ready=True, allow_actions=False, tasks_only=False,
                                                 url="http://127.0.0.1:17867/read-only/mcp", port=17867,
                                                 recipe_activity=RecipeActivity(Event()))
                    ui.render("ready")
                    ui.show_map()
                    ui.show_recipes()
                    browser = ui.recipe_panel
                    self.assertFalse(browser.tree.get_children())
                    self.assertTrue(browser.copy.instate(["disabled"]))
                    store = browser.store
                    previous, updated = self.populate(store, ui.page_map)
                    browser.load(0)
                    for tag in LANGUAGES:
                        ui.preference = tag
                        ui.change_language()
                        ui.service.tasks_only = True
                        ui.service.url = "http://127.0.0.1:17867/tasks/mcp"
                        ui.last_state = None
                        ui.render("ready")
                        self.assertIn("run_task", ui.prompt_box.get("1.0", "end"))
                        self.assertIn("/tasks/mcp", ui.prompt_box.get("1.0", "end"))
                        self.assertTrue(ui.access_box.instate(["disabled"]))
                        for tab in range(4):
                            browser.tabs.select(tab)
                            root.update()
                            browser.load(0)
                            tree = browser.tree
                            key = tree.get_children()[0]
                            tree.focus(key)
                            tree.selection_set(key)
                            browser.select()
                            browser.expand(None)
                            if tab == 0:
                                self.assertIn(browser.s["readback"], tree.item(tree.get_children(key)[0], "text"))
                            elif tab == 1:
                                self.assertTrue(browser.copy.instate(["!disabled"]))
                                with patch.object(browser, "_copy") as copy:
                                    browser.copy.invoke()
                                    draft = json.loads(copy.call_args.args[0])
                                    self.assertEqual(draft["source"], "observation")
                            elif tab == 2:
                                self.assertTrue(browser.extra.instate(["!disabled"]))
                                with patch.object(browser, "_copy") as copy:
                                    browser.extra.invoke()
                                    self.assertNotIn("PRIVATE-TEXT", copy.call_args.args[0])
                            else:
                                child = tree.get_children(key)[0]
                                tree.selection_set(child)
                                browser.select()
                                self.assertTrue(browser.extra.instate(["!disabled"]))
                                with patch("desktop_core.recipe_window.messagebox.askyesno", return_value=False):
                                    browser.extra.invoke()
                                self.assertEqual(store.lookup_variant(APP, "q", "uia", PAGE)["recipe_id"], updated)
                    with patch("desktop_core.recipe_window.messagebox.askyesno", return_value=True):
                        browser.extra.invoke()
                    self.assertEqual(store.lookup_variant(APP, "q", "uia", PAGE)["recipe_id"], previous)
                    # A visible draft cannot be copied under a different application's selection.
                    browser.tabs.select(1)
                    root.update()
                    browser.load(0)
                    draft_id = browser.tree.get_children()[0]
                    browser.tree.selection_set(draft_id)
                    browser.select()
                    ui.page_map.register("a" * 64, "Other.exe", enabled=False)
                    with patch.object(browser, "_copy") as copy:
                        browser.copy.invoke()
                        copy.assert_not_called()
                    self.assertEqual(browser.status.cget("text"), browser.s["draft_stale"])
                    ui.page_map.choose(APP)
                    panel = ui.map_panel
                    panel.window.after_cancel(panel.timer)
                    panel.refresh()
                    key = panel.tree.get_children()[0]
                    panel.expand(key=key)
                    self.assertFalse(panel.tree.exists(key + "-pending"))
                    with patch("desktop_core.map_window.messagebox.askyesno", return_value=True):
                        panel.clear.invoke()
                    self.assertEqual(ui.page_map.read_page_map()["page_count"], 0)
                    self.assertEqual(len(store.read_recipes()["recipes"]), 2)
                    panel.close()
                    browser.window.destroy()
                    ui.page_map.close()
                    self.assertEqual(errors, [])
            finally:
                # This test tears down a launcher without its normal mainloop. Cancel its
                # callbacks before another test creates a new Tcl interpreter on this thread.
                for callback in root.tk.splitlist(root.tk.call("after", "info")):
                    root.after_cancel(callback)
                root.destroy()

    @unittest.skipUnless(os.environ.get("DELTA_TEST_GUI") == "1", "requires a designated Windows UI test session")
    def test_map_selection_multi_page_and_controls(self):
        import tkinter as tk
        from desktop_core.map_library import MapLibrary
        from desktop_core.map_window import MapWindow
        other = "d"*64
        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                patch("desktop_core.map_window.processes", return_value=[("Sample.exe  ·  PID 9", (9, APP))]):
            lib = MapLibrary(remember=True, observe=False)
            lib.resume_saved()
            root = tk.Tk()
            root.withdraw()
            errors = []
            root.report_callback_exception = lambda t, e, b: errors.append((t.__name__, str(e)))
            try:
                view = MapWindow(root, lib, catalog("en"))
                self.assertTrue(view.clear.instate(["disabled"]))
                view.choice.current(0)
                with patch("desktop_core.map_observer.application_info", return_value=(other, "Sample.exe")):
                    view.start.invoke()
                self.assertFalse(lib.maps)
                with patch("desktop_core.map_observer.application_info", return_value=(APP, "Sample.exe")):
                    view.start.invoke()
                self.assertTrue(lib.eligible(APP))
                for i in range(215):
                    lib.maps[APP].update(str(i), 0, [(("Button", "btn", "Open"), 1)])
                lib.register(other, "Sample.exe", enabled=False).update("Other", 0, [])
                view.render()
                self.assertEqual(len(view.tree.get_children()), 1)
                view.apps.selection_set(APP)
                root.update()
                self.assertEqual(lib.config.selected, APP)
                self.assertEqual(len(view.tree.get_children()), 215)
                self.assertIn("Open", view.tree.item(view.tree.get_children()[0], "text"))
                self.assertTrue(view.clear.instate(["disabled"]))
                view.stop.invoke()
                self.assertTrue(lib.config.paused)
                self.assertTrue(view.clear.instate(["!disabled"]))
                view.stop.invoke()
                self.assertFalse(lib.eligible(other))
                self.assertTrue(lib.eligible(APP))
                view.resume.invoke()
                self.assertFalse(lib.eligible(APP))
                with patch("desktop_core.map_window.messagebox.askyesno", return_value=True):
                    view.remove.invoke()
                root.update()
                self.assertEqual(view.current, other)
                self.assertEqual(len(view.tree.get_children()), 1)
                self.assertEqual(lib.register(APP, enabled=False).restored_pages, 215)
                view.close()
                self.assertFalse(errors)
            finally:
                lib.close()
                root.destroy()

    @unittest.skipUnless(os.environ.get("DELTA_TEST_GUI") == "1", "requires a designated Windows UI test session")
    def test_conflicting_paths_show_intermediate_in_map_and_suspend_draft_copy(self):
        import tkinter as tk
        from desktop_core.map_library import MapLibrary
        from desktop_core.map_window import MapWindow
        from desktop_core.recipe_window import RecipeWindow

        with TemporaryDirectory() as tmp, patch.dict(os.environ, {"LOCALAPPDATA": tmp}), \
                patch("desktop_core.map_window.processes", return_value=[]):
            library = MapLibrary(observe=False)
            atlas = library.register(APP, "Sample.exe", enabled=False)
            middle = done = None
            for i in range(4):
                atlas.break_route()
                path = ("Submit", "Finish") if i < 2 else ("Submit", "Loading", "Finish")
                for j, text in enumerate(path):
                    obs = Observation("test", 30, 30, [Element("btn", "Button", text, (0, 0, 5, 5), "uia",
                        ["invoke"], text_source="control_name", locator={"automation_id": text.lower()})])
                    via = ("pointer_observed", ("Button", "submit", "Submit")) if j == 1 else None
                    atlas.update("Sample", 0, structure(obs)[0], via, hwnd=11, observation=obs)
                    if text == "Loading":
                        middle = atlas.previous
                    if text == "Finish":
                        done = atlas.previous
            root = tk.Tk()
            root.withdraw()
            errors = []
            root.report_callback_exception = lambda t, e, b: errors.append((t.__name__, str(e)))
            try:
                view = MapWindow(root, library, catalog("en"))
                browser = RecipeWindow(root, catalog("en"), atlas=library)
                browser.tabs.select(1)
                root.update()
                for lang in LANGUAGES:
                    strings = catalog(lang)
                    view.translate(strings)
                    view.render()
                    view.expand(key=done)
                    expected = strings["learning"]["possible_skipped_page"]
                    self.assertIn(expected, view.tree.item(done, "text"))
                    details = [view.tree.item(k, "text") for k in view.tree.get_children(done)]
                    self.assertTrue(any(strings["learning"]["may_pass_through"] in line and
                                        "Loading" in line for line in details))
                    browser.translate(strings)
                    key = browser.tree.get_children()[0]
                    browser.tree.selection_set(key)
                    browser.select()
                    self.assertIn(expected, browser.status.cget("text"))
                    self.assertIn(middle[:10], browser.status.cget("text"))
                    self.assertTrue(browser.copy.instate(["disabled"]))
                view.close()
                browser.window.destroy()
                self.assertEqual(errors, [])
            finally:
                library.close()
                root.destroy()

    @staticmethod
    def populate(store: RecipeStore, atlas):
        desktop = Mock(app_id=APP)
        desktop.snapshot.return_value = (1, None, PAGE)
        desktop.target.return_value = (1, None, Mock(id="txt"))
        ticket = Dispatch()
        ticket.done.set()
        desktop.dispatch.return_value = ticket
        executor = Recipes(store)
        with patch("desktop_core.recipes.native_session", return_value=nullcontext(desktop)):
            proofs = []
            for name in ("A", "B"):
                rule = Recipe.model_validate({"name": name, "app_id": APP, "steps": [
                    {"op": "set_text", "page_id": PAGE, "target": {"role": "Edit", "automation_id": "q"},
                     "value_param": "value"},
                ]})
                proofs.append(executor._run("verify", str(uuid4()), 1, 2, rule, {"value": "PRIVATE-TEXT"}, 1000))
            first = store.bind_recipe_variant("q", proofs[0]["request_id"])
            new = store.change_recipe_variant(APP, "q", PAGE, first["recipe_id"], 0, proofs[1]["request_id"])
            desktop.snapshot.return_value = (1, None, "2"*24)
            executor._run("run", str(uuid4()), 1, 2, rule, {"value": "PRIVATE-TEXT"}, 1000)
        atlas = atlas.register(APP, "Sample.exe", enabled=False)
        for _ in range(2):
            atlas.break_route()
            for text in ("Show", "Finish"):
                obs = Observation("test", 30, 30, [Element("test", "Button", text, (0, 0, 5, 5), "uia",
                    ["invoke"], text_source="control_name", locator={"automation_id": text.lower()})])
                via = ("invoke_observed", ("Button", "show", "Show")) if text == "Finish" else None
                atlas.update("QA", 0, structure(obs)[0], via, hwnd=12, observation=obs)
        atlas.state("stopped", None)
        return first["recipe_id"], new["recipe_id"]


if __name__ == "__main__":
    unittest.main()
