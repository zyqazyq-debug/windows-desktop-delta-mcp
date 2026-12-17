import asyncio
import unittest
from unittest.mock import Mock, patch

from desktop_core import mcp_server as mcp
from desktop_core.gui import connection_commands
from desktop_core.models import Element, Observation
from desktop_core.page_map import PageMap, structure


def page(text, *, scoped=False):
    nodes = [Element("group", "Group", "", (0, 0, 60, 40), "uia"),
             Element("field", "Edit", text, (0, 0, 40, 20), "uia", parent_id="group",
                     locator={"name": "File name", "automation_id": "file"}, text_source="uia_value")]
    meta = {"title": "Fixture", "backend": "uia", "window_class": "Fixture"}
    if scoped:
        meta["scope_root"] = "group"
    return Observation("test", 300, 200, nodes, meta)


class TargetTests(unittest.TestCase):
    def setUp(self):
        mcp.reset_observations()
        self.backend = Mock(hwnd=42, pid=17, backend="uia", last_enumerated=2)

    def test_late_value_outside_preview_returns_only_matching_field(self):
        self.backend.observe.side_effect = [page("Loading"), page("Loading"), page("Done")]
        with patch.object(mcp, "WindowsBackend", return_value=self.backend):
            initial = mcp.inspect_window(42, 17, limit=1)
            self.assertEqual([e["role"] for e in initial["elements"]], ["Group"])
            hit = asyncio.run(mcp.wait_for_target(42, 17, observation_id=initial["observation_id"],
                role="Edit", name="FILE NAME", expected_value="Done", interval_ms=100))
        self.assertEqual((hit["status"], hit["samples_this_call"], hit["matching_count"]), ("matched", 2, 1))
        self.assertEqual(hit["elements"][0]["text"], "Done")
        self.assertEqual(mcp.find_controls(hit["observation_id"], "File name")["matching_count"], 1)
        self.assertEqual(len(mcp._snapshots), 2)

    def test_typed_empty_value_and_protected_field(self):
        obs = page("")
        self.backend.observe.return_value = obs
        with patch.object(mcp, "WindowsBackend", return_value=self.backend):
            args = dict(role="Edit", name="File name", expected_value="", timeout_ms=0)
            self.assertEqual(asyncio.run(mcp.wait_for_target(42, 17, **args))["status"], "matched")
            obs.elements[-1].locator["protected"] = True
            self.assertEqual(asyncio.run(mcp.wait_for_target(42, 17, **args))["status"], "timeout")

    def test_live_subtree_versions_cache_and_actions(self):
        full, first, second = page("Before"), page("Before", scoped=True), page("After", scoped=True)
        self.backend.observe.return_value = full
        branch = Mock(hwnd=42, pid=17, backend="uia", last_enumerated=2, scope_key=(full.id, "group"))
        branch2 = Mock(hwnd=42, pid=17, backend="uia", last_enumerated=2, scope_key=branch.scope_key)
        self.backend.subtree.return_value, branch.subtree.return_value = branch, branch2
        branch.observe.return_value, branch2.observe.return_value = first, second
        with patch.object(mcp, "WindowsBackend", return_value=self.backend):
            base = mcp.inspect_window(42, 17)
            scoped = mcp.inspect_window(42, 17, observation_id=base["observation_id"], live_root_id="group")
            cached = mcp.inspect_window(42, 17, observation_id=scoped["observation_id"], include_metrics=True)
            self.assertEqual((cached["metrics"]["nodes_visited"], cached["samples_this_call"]), (0, 0))
            delta = mcp.inspect_window(42, 17, since_version=scoped["version"], include_metrics=True)
            self.assertEqual((delta["mode"], delta["upserted"][0]["text"], delta["metrics"]["scope"]),
                             ("delta", "After", "subtree"))
            self.assertEqual(mcp.act(second.id, "field", "set_text")["reason"], "full_window_observation_required")
            self.assertEqual(mcp.inspect_window(42, 17, since_version=delta["version"])["status"], "resync_required")
            self.backend.observe.assert_called_once()
            branch.observe.assert_called_once()

    def test_wait_does_not_use_other_branch_when_anchor_is_gone(self):
        self.backend.observe.return_value = page("Same text")
        scoped = Mock()
        self.backend.subtree.return_value = scoped
        scoped.observe.side_effect = ValueError("subtree_root_unavailable")
        with patch.object(mcp, "WindowsBackend", return_value=self.backend):
            ref = mcp.inspect_window(42, 17)["observation_id"]
            hit = asyncio.run(mcp.wait_for_target(42, 17, observation_id=ref, root_id="group", query="Same text"))
        self.assertEqual((hit["status"],hit["reason"]), ("unavailable", "subtree_root_unavailable"))
        self.backend.observe.assert_called_once()


class MapTests(unittest.TestCase):
    def test_two_routes_one_dialog_and_values_are_not_retained(self):
        atlas = PageMap()
        self.addCleanup(atlas.close)
        home = [(("Button", "save", "Save"), 1)]
        fields, _ = structure(page("Example-A.txt"))
        changed, _ = structure(page("Example-B.txt"))
        self.assertEqual(fields, changed)
        atlas.update("Main", False, home)
        atlas.update("#32770", True, fields, ("menu_observed", ("MenuBar", "", "")))
        atlas.update("#32770", True, changed)
        atlas.update("Main", False, home)
        atlas.update("#32770", True, changed, ("invoke_observed", ("Button", "save", "Save")))
        report = atlas.read_page_map()
        self.assertEqual(report["page_count"], 2)
        dialog = next(p for p in report["pages"] if p["owned_window"])
        detail = atlas.read_page_map(dialog["page_id"], report["map_id"])
        self.assertEqual(dialog["visits"], 2)
        self.assertEqual({e["evidence"] for e in detail["incoming"]}, {"menu_observed", "invoke_observed"})
        self.assertNotIn("Example-", str(detail))
        self.assertEqual(atlas.read_page_map(map_id="old")["status"], "selection_changed")

    def test_gui_commands_share_http_url_and_stdio_preserves_read_only(self):
        url = "http://127.0.0.1:17867/read-only/mcp"
        with patch("desktop_core.gui.shutil.which", return_value="claude.cmd"):
            cmds = connection_commands(url, False, "C:/User's Tools/Delta.exe")
        self.assertTrue(cmds["cli"].endswith(url) and cmds["claude_http"].endswith(url))
        self.assertIn("-- 'C:/User''s Tools/Delta.exe' --mcp --read-only", cmds["claude_stdio"])
