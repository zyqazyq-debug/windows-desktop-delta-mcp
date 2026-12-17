from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import win32con
import win32gui

from desktop_core.map_store import MapStore
from desktop_core.models import Element
from desktop_core.recipe_desktop import Review
from desktop_core.recipe_routes import choose_route
from desktop_core.recipe_spec import Target


class RecipeRouteTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.patch("desktop_core.recipe_routes.setting_file", return_value=self.base / "port.txt")
        self.check_owner = self.patch("desktop_core.recipe_routes._require_owner")
        self.post = self.patch("win32gui.PostMessage")
        self.app = "a" * 64
        self.src, self.hidden, self.dest = ("a" * 24, "b" * 24, "c" * 24)
        self.db = None
        self.desktop = Mock(app_id=self.app)
        self.page = self.src
        self.button = Element(
            "btn",
            "Button",
            "Save As",
            (0, 0, 4, 4),
            "uia",
            actions=["invoke"],
            text_source="control_name",
            parent_id="bar",
        )
        self.view = SimpleNamespace(
            elements=[Element("bar", "ToolBar", "", (0, 0, 8, 8), "uia"), self.button]
        )
        self.desktop.snapshot.side_effect = lambda *a: (42, self.view, self.page)
        self.step = SimpleNamespace(
            target=Target(role="Button", name="Save As"),
            routes=SimpleNamespace(
                source_pages=[self.src, self.hidden],
                dest_page_id=self.dest,
                command_name="Save As",
                order=["toolbar", "menu"],
            ),
        )

    def patch(self, name, **kwargs):
        patcher = patch(name, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def record(self, kind, evidence=None, src=None, dest=None, command_id=None):
        if self.db is None:
            folder = self.base / "maps"
            folder.mkdir()
            self.db = MapStore(folder / (self.app + ".sqlite3"))
            self.addCleanup(self.db.close)
        src, dest = src or self.page, dest or self.dest
        self.db.visit(src, "MAIN", False, [], None, "window_sequence", None)
        via = {
            "role": "Button" if kind == "toolbar" else "MenuItem",
            "container": "ToolBar" if kind == "toolbar" else "MenuBar",
            "name": "Save As",
        }
        if command_id is None and kind == "menu":
            command_id = 257
        if command_id is not None:
            via["automation_id"] = str(command_id)
        self.db.visit(
            dest,
            "#32770",
            True,
            [],
            src,
            evidence or ("pointer_observed" if kind == "toolbar" else "menu_observed"),
            via,
        )

    def choose(self, *, allowed=None):
        return choose_route(self.desktop, 42, self.step, self.app, 1, allowed=allowed)

    def menu(self, items=((257, "Save &As\tF12"),), parent_flags=0):
        menu = win32gui.CreateMenu()
        self.addCleanup(win32gui.DestroyMenu, menu)
        sub = win32gui.CreatePopupMenu()
        win32gui.AppendMenu(menu, win32con.MF_POPUP | parent_flags, sub, "&File")
        for command, label in items:
            win32gui.AppendMenu(sub, win32con.MF_STRING, command, label)
        self.patch("win32gui.GetMenu", return_value=menu)
        return sub

    def test_map_is_readonly_and_missing_or_weak_evidence_cannot_execute(self):
        with self.assertRaisesRegex(Review, "route_unavailable"):
            self.choose()
        self.assertFalse((self.base / "maps").exists())
        self.record("toolbar", "focus_observed")
        self.record("menu", "window_sequence")
        with self.assertRaisesRegex(Review, "route_unavailable"):
            self.choose()
        self.desktop.dispatch.assert_not_called()
        self.post.assert_not_called()

    def test_toolbar_prefers_unique_action_and_prepare_is_read_only(self):
        self.record("toolbar")
        self.record("menu")
        route = self.choose()
        self.assertEqual((route.kind, route.page_id), ("toolbar", self.src))
        self.desktop.dispatch.assert_not_called()
        self.assertIs(route.dispatch(), self.desktop.dispatch.return_value)
        self.desktop.dispatch.assert_called_once_with(
            42, self.view, self.button, "invoke", "", 1, "uia", "foreground_click"
        )
        with self.assertRaisesRegex(Review, "route_already_consumed"):
            route.dispatch()

    def test_run_chooses_a_verified_menu_over_a_visible_untried_toolbar(self):
        self.record("toolbar")
        self.record("menu")
        self.menu()
        permitted = {(self.src, "menu")}
        route = self.choose(allowed=lambda page, kind: (page, kind) in permitted)
        self.assertEqual(route.kind, "menu")
        permitted.clear()
        with self.assertRaisesRegex(Review, "route_not_verified"):
            route.dispatch()
        self.post.assert_not_called()
        self.desktop.dispatch.assert_not_called()

    def test_unverified_reason_requires_a_currently_usable_observed_route(self):
        self.record("toolbar")
        with self.assertRaisesRegex(Review, "route_not_verified"):
            self.choose(allowed=lambda page, kind: False)
        self.button.enabled = False
        with self.assertRaisesRegex(Review, "route_unavailable"):
            self.choose(allowed=lambda page, kind: False)
        self.desktop.dispatch.assert_not_called()

    def test_hidden_toolbar_variant_requires_its_own_edge_then_dispatches_once(self):
        self.record("toolbar")
        self.record("menu")
        self.page, self.view.elements = self.hidden, []
        self.menu()
        with self.assertRaisesRegex(Review, "route_unavailable"):
            self.choose()
        self.record("menu")
        route = self.choose()
        self.assertEqual((route.kind, route.page_id), ("menu", self.hidden))
        self.post.assert_not_called()
        self.assertTrue(route.dispatch().returned)
        self.post.assert_called_once_with(42, win32con.WM_COMMAND, 257, 0)
        self.desktop.dispatch.assert_not_called()

    def test_historical_conflicting_destination_and_duplicate_toolbar_block(self):
        self.record("toolbar")
        self.view.elements.append(
            Element(
                "another",
                "Button",
                "Save As",
                (4, 4, 8, 8),
                "uia",
                actions=["invoke"],
                text_source="control_name",
                parent_id="bar",
            )
        )
        with self.assertRaisesRegex(Review, "ambiguous_control"):
            self.choose()
        self.view.elements.pop()
        self.record("toolbar", dest="e" * 24)
        with self.assertRaisesRegex(Review, "ambiguous_route_evidence"):
            self.choose()
        self.desktop.dispatch.assert_not_called()

    def test_reused_menu_id_or_title_and_disabled_parent_block(self):
        self.record("menu")
        submenu = self.menu()
        win32gui.AppendMenu(submenu, win32con.MF_STRING, 258, "Save As")
        with self.assertRaisesRegex(Review, "ambiguous_menu_command"):
            self.choose()
        win32gui.RemoveMenu(submenu, 1, win32con.MF_BYPOSITION)
        win32gui.AppendMenu(submenu, win32con.MF_STRING, 257, "Delete")
        with self.assertRaisesRegex(Review, "ambiguous_menu_command_id"):
            self.choose()
        win32gui.RemoveMenu(submenu, 1, win32con.MF_BYPOSITION)
        win32gui.EnableMenuItem(win32gui.GetMenu(42), 0, win32con.MF_BYPOSITION | win32con.MF_GRAYED)
        with self.assertRaisesRegex(Review, "route_unavailable"):
            self.choose()
        self.post.assert_not_called()

    def test_stale_menu_id_or_shifted_path_is_checked_again_before_send(self):
        self.record("menu")
        submenu = self.menu()
        route = self.choose()
        win32gui.RemoveMenu(submenu, 0, win32con.MF_BYPOSITION)
        win32gui.AppendMenu(submenu, win32con.MF_STRING, 259, "Save As")
        with self.assertRaisesRegex(Review, "menu_command_changed"):
            route.dispatch()
        win32gui.RemoveMenu(submenu, 0, win32con.MF_BYPOSITION)
        win32gui.AppendMenu(submenu, win32con.MF_STRING, 257, "Save As")
        route = self.choose()
        win32gui.InsertMenu(submenu, 0, win32con.MF_BYPOSITION | win32con.MF_STRING, 288, "Other")
        with self.assertRaisesRegex(Review, "menu_changed_before_action"):
            route.dispatch()
        self.post.assert_not_called()

    def test_owner_and_map_changes_stop_a_prepared_route(self):
        self.record("menu")
        self.menu()
        route = self.choose()
        self.check_owner.side_effect = [None, Review("route_owner_changed")]
        with self.assertRaisesRegex(Review, "route_owner_changed"):
            route.dispatch()
        self.check_owner.side_effect = None
        route = self.choose()
        self.db.db.execute("DELETE FROM edges")
        with self.assertRaisesRegex(Review, "route_unavailable"):
            route.dispatch()
        self.post.assert_not_called()

    def test_uncertain_menu_dispatch_cannot_fall_back_or_be_replayed(self):
        self.record("menu")
        self.menu()
        route = self.choose()
        self.post.side_effect = RuntimeError("delivery unknown")
        ticket = route.dispatch()
        self.assertFalse(ticket.returned)
        self.assertIsNotNone(ticket.error)
        with self.assertRaisesRegex(Review, "route_already_consumed"):
            route.dispatch()
        self.post.assert_called_once()
        self.desktop.dispatch.assert_not_called()
