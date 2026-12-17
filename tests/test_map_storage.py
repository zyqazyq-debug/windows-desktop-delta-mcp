from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import os
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from desktop_core.map_store import MapStore
from desktop_core.models import Element, Observation
from desktop_core.page_map import PageMap, structure
from desktop_core.settings import read_setting, write_setting


class LocalMapTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.directory = Path(temp.name)
        self.addCleanup(temp.cleanup)

    def select(self, key):
        atlas = PageMap(self.directory)
        self.addCleanup(atlas.close)
        atlas.attach(key * 64)
        return atlas

    def test_resume_app_without_creating_an_edge_across_sessions(self):
        a = self.select("a")
        a.update("Home", False, [])
        a.update("Dialog", True, [], ("menu_observed", ("MenuBar", "", "")))
        b = self.select("a")
        self.assertNotEqual(a.map_id, b.map_id)
        self.assertEqual(b.read_page_map()["restored_pages"], 2)
        b.update("Home", False, [])
        b.update("Dialog", True, [], ("pointer_observed", ("Button", "save", "Save", "ToolBar")))
        graph = a.read_page_map()
        self.assertEqual(graph["edge_count"], 2)
        dialog = next(p for p in graph["pages"] if p["owned_window"])
        routes = a.read_page_map(dialog["page_id"])["incoming"]
        self.assertEqual([e["visits"] for e in routes], [1, 1])
        self.assertEqual(dialog["visits"], 2)
        self.assertEqual(self.select("b").read_page_map()["page_count"], 0)

    def test_concurrent_recorders_keep_every_visit_and_edge(self):
        recorders = [self.select("a"), self.select("a")]
        def record(atlas):
            for _ in range(10):
                atlas.update("Home", False, [])
                atlas.update("Dialog", True, [])
        with ThreadPoolExecutor(2) as executor:
            list(executor.map(record, recorders))
        graph = recorders[0].read_page_map()
        self.assertEqual([p["visits"] for p in graph["pages"]], [20, 20])
        counts = [recorders[0].read_page_map(p["page_id"])["incoming"][0]["visits"] for p in graph["pages"]]
        self.assertEqual(counts, [18, 20])

    def test_one_command_can_have_two_kinds_of_evidence(self):
        atlas = self.select("a")
        button = ("Button", "save", "Save As", "ToolBar")
        for signal in ("pointer_observed", "invoke_observed"):
            atlas.update("Home", False, [])
            atlas.update("Dialog", True, [], (signal, button))
        dialog = next(p for p in atlas.read_page_map()["pages"] if p["owned_window"])
        routes = atlas.read_page_map(dialog["page_id"])["incoming"]
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["visits"], 2)
        self.assertEqual(routes[0]["signals"], ["invoke_observed", "pointer_observed"])

    def test_future_schema_is_preserved(self):
        path = self.directory / "future.sqlite3"
        conn = sqlite3.connect(path)
        conn.execute("PRAGMA user_version=17")
        conn.close()
        with self.assertRaisesRegex(ValueError, "unsupported_page_map_version"):
            MapStore(path)
        conn = sqlite3.connect(path)
        try:
            self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 17)
        finally:
            conn.close()

    def test_invalid_archive_does_not_replace_an_open_map(self):
        atlas = self.select("a")
        atlas.update("Home", False, [])
        bad = self.directory / ("b"*64 + ".sqlite3")
        bad.write_bytes(b"invalid archive for test")
        with self.assertRaises(sqlite3.DatabaseError):
            atlas.attach("b"*64)
        self.assertEqual(atlas.read_page_map()["page_count"], 1)
        self.assertEqual(bad.read_bytes(), b"invalid archive for test")

    def test_data_items_and_filename_values_are_excluded(self):
        def node(id, role, label, parent=None, automation_id=""):
            return Element(id, role, label, (0,0,1,1), "uia", locator={"automation_id":automation_id},
                           parent_id=parent, text_source="control_name")
        rows = [node("root", "List", ""), node("row", "ListItem", "Record 312", "root"),
                node("open", "Button", "Confidential sample", "row")]
        fields, _ = structure(Observation("test",10,10,rows,{}))
        self.assertNotIn("Confidential", str(fields))
        rows = [node("filename","ComboBox","filename-a.txt",automation_id="1148"),
                node("accept","Button","Save",automation_id="1"), node("path","Button","private-path.txt")]
        fields, _ = structure(Observation("test",10,10,rows,{"window_class":"#32770"}))
        self.assertNotIn(".txt",str(fields))
        self.assertIn("Save",str(fields))

    def test_gui_resumes_saved_identity_and_stop_clears_automatic_recording(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.directory)}):
            atlas = PageMap(remember=True)
            atlas.attach("a"*64)
            atlas.update("Home", False, [])
            self.assertTrue(write_setting("map-application", "a"*64))
            with patch.object(atlas, "_start") as start:
                atlas.resume_saved()
                start.assert_called_once_with(None, "a"*64)
            atlas.close()
            self.assertEqual(read_setting("map-application"), "a"*64)
            atlas.stop()
            reopened = PageMap(remember=True)
            self.addCleanup(reopened.close)
            with patch.object(reopened, "_start") as start:
                reopened.resume_saved()
                start.assert_not_called()
            self.assertEqual(reopened.status, "stopped")
            self.assertEqual(reopened.read_page_map()["page_count"], 1)
            reopened.attach("a"*64)
            self.assertEqual(reopened.read_page_map()["restored_pages"], 1)

    def test_clear_is_scoped_paused_and_checks_live_revision(self):
        atlas = self.select("a")
        second = self.select("a")
        other = self.select("b")
        other.update("Other", False, [])
        atlas.update("Home", False, [])
        first = atlas.read_page_map()
        second.update("New", False, [])
        self.assertEqual(atlas.clear_selected(first["map_id"], first["revision"]), "selection_changed")
        self.assertEqual(atlas.read_page_map()["page_count"], 2)
        view = atlas.read_page_map()
        with patch.object(atlas, "thread") as thread:
            thread.is_alive.return_value = True
            self.assertEqual(atlas.clear_selected(view["map_id"], view["revision"]), "pause_required")
        self.assertEqual(atlas.clear_selected(view["map_id"], view["revision"]), "cleared")
        self.assertEqual(atlas.read_page_map()["page_count"], 0)
        self.assertEqual(other.read_page_map()["page_count"], 1)
        self.assertEqual(atlas.read_page_map(map_id=view["map_id"])["status"], "selection_changed")
