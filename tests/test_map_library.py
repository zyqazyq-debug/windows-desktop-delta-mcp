import asyncio
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from desktop_core.map_catalog import MapCatalog
from desktop_core.map_library import MapLibrary
from desktop_core.map_observer import ForegroundVisit
from desktop_core.mcp_server import create_server
from desktop_core.settings import write_setting

A, B, C = (x * 64 for x in "abc")
HOME = [(("Button", "open", "Open"), 1)]
OPEN = ("pointer_observed", ("Button", "open", "Open"))


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.enter = patch.dict(os.environ, {"LOCALAPPDATA": self.tmp.name})
        self.enter.start()
        self.addCleanup(self.enter.stop)
        self.location = Path(self.tmp.name)/"Windows Desktop Delta"/"maps"

    def library(self, remember=True):
        library = MapLibrary(self.location, remember=remember, observe=False)
        self.addCleanup(library.close)
        if remember:
            library.resume_saved()
        return library

    def test_independent_graphs_same_shape_distinct_browsing_and_no_bridge(self):
        library = self.library()
        first = library.register(A, r"C:\Private\Records\Same.exe")
        second = library.register(B, r"D:\Programs\Same.exe")
        for app in (first, second):
            app.update("Main", 0, HOME)
        first.update("Preview", 1, [], OPEN)
        old = library.read_page_map(app_id=A)
        self.assertEqual(old["edge_count"], 1)
        self.assertEqual(library.read_page_map()["page_count"], 1)
        self.assertEqual(library.read_page_map(map_id=old["map_id"])["status"], "selection_changed")
        self.assertEqual(library.read_page_map(app_id=C)["status"], "unknown_application")
        self.assertEqual(library.read_workflow_candidates(app_id=C)["status"], "unknown_application")
        library.choose(A)
        self.assertEqual(library.read_page_map()["map_id"], old["map_id"])
        self.assertNotIn("Private", json.dumps(library.list_page_maps()))
        self.assertEqual(library.list_page_maps(limit=1)["next_offset"], 1)
        self.assertEqual(library.list_page_maps(offset=1)["applications"][0]["app_id"], B)
        self.assertEqual(len(list(self.location.glob("*.sqlite3"))), 3)
        library.close()
        reopened = self.library()
        self.assertEqual(reopened.read_page_map()["app_id"], A)
        self.assertEqual(reopened.read_page_map()["restored_pages"], 2)
        self.assertEqual(reopened.read_page_map(app_id=B)["restored_pages"], 1)
        reopened.maps[A].update("After", 0, [])
        self.assertEqual(reopened.read_page_map()["edge_count"], 1)

    def test_pause_all_respects_individual_disables_and_rejects_late_sample(self):
        lib = self.library()
        lib.register(A)
        lib.register(B)
        visit = ForegroundVisit(lib, A, lib.changed)
        visit.update("Home", 0, HOME)
        lib.choose(A)
        self.assertTrue(visit.update("Detail", 1, [], OPEN))
        lib.set_enabled(A, False)
        self.assertFalse(visit.update("TooLate", 0, []))
        self.assertTrue(lib.eligible(B))
        lib.pause_all()
        inactive = self.library()
        self.assertFalse(inactive.eligible(A))
        self.assertFalse(inactive.eligible(B))
        inactive.pause_all(False)
        self.assertFalse(inactive.eligible(A))
        self.assertTrue(inactive.eligible(B))
        self.assertEqual(inactive.read_page_map(app_id=A)["page_count"], 2)
        with self.assertRaisesRegex(ValueError, "learning_list_changed"):
            lib.set_enabled(A, True)
        self.assertFalse(lib.eligible(A))
        self.assertTrue(lib.eligible(B))

    def test_remove_keeps_db_and_does_not_restart_a_paused_app(self):
        lib = self.library()
        lib.register(A).update("Original", 0, HOME)
        lib.register(B)
        lib.pause_all()
        lib.forget(A)
        reopened = self.library()
        self.assertEqual(reopened.list_page_maps()["count"], 1)
        self.assertFalse(reopened.eligible(B))
        self.assertEqual(reopened.read_page_map(app_id=A)["status"], "unknown_application")
        reopened.register(A)
        self.assertFalse(reopened.eligible(A))
        self.assertEqual(reopened.read_page_map()["restored_pages"], 1)
        reopened.pause_all(False)
        self.assertTrue(reopened.eligible(A))

    def test_clear_is_scoped_and_stale_confirmation_is_rejected(self):
        lib = self.library()
        for app in (A, B):
            lib.register(app).update("Title", 0, [])
        ready = lib.read_page_map()
        self.assertEqual(lib.clear_selected(ready["map_id"], ready["revision"]), "pause_required")
        lib.set_enabled(B, False)
        ready = lib.read_page_map()
        lib.choose(A)
        self.assertNotEqual(lib.clear_selected(ready["map_id"], ready["revision"]), "cleared")
        lib.choose(B)
        self.assertEqual(lib.clear_selected(ready["map_id"], ready["revision"]), "cleared")
        self.assertEqual(lib.read_page_map()["page_count"], 0)
        self.assertEqual(lib.read_page_map(app_id=A)["page_count"], 1)

    def test_cli_duplicates_and_pid_reuse(self):
        lib = self.library(False)
        with patch("desktop_core.map_observer.application_info",
                   side_effect=[(A, "A.exe"), (B, "B.exe"), (A, "A.exe"), (B, "B.exe")]):
            lib.start_many([3,4,5])
            with self.assertRaisesRegex(ValueError, "process_changed"):
                lib.start(3, expected_key=A)
        self.assertEqual(lib.list_page_maps()["count"], 2)
        self.assertEqual(lib.read_page_map()["app_id"], A)
        self.assertFalse((self.location / "learning-index.sqlite3").exists())

    def test_legacy_identity_is_migrated_only_once(self):
        self.assertTrue(write_setting("map-application", A))
        lib = self.library()
        self.assertTrue(lib.eligible(A))
        lib.forget(A)
        self.assertEqual(self.library().list_page_maps()["count"], 0)

    def test_legacy_paused_graph_keeps_previous_page_count(self):
        temp = self.library(False)
        temp.register(A).update("Legacy", 0, HOME)
        self.assertTrue(write_setting("map-paused", A))
        lib = self.library()
        self.assertFalse(lib.eligible(A))
        self.assertEqual(lib.read_page_map()["restored_pages"], 1)

    def test_unknown_registry_version_is_not_overwritten(self):
        catalog = MapCatalog(self.location)
        catalog.load()
        db = sqlite3.connect(catalog.path)
        db.execute("PRAGMA user_version=17")
        db.close()
        lib = self.library()
        self.assertEqual(lib.list_page_maps()["status"], "error")
        self.assertFalse(lib.eligible(A))
        with self.assertRaises(ValueError):
            lib.register(A)
        db = sqlite3.connect(catalog.path)
        self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 17)
        db.close()

    def test_bound_maps_expose_only_read_tools(self):
        lib = self.library()
        lib.register(A)
        lib.register(B)
        for args in ({"read_only":True}, {}):
            server = create_server(page_map=lib, **args)
            tools = asyncio.run(server.list_tools())
            names = {t.name for t in tools if "map" in t.name}
            self.assertEqual(names, {"list_page_maps","read_page_map"})
            self.assertTrue(all(t.annotations.readOnlyHint for t in tools if t.name in names))
        tasks = asyncio.run(create_server(tasks_only=True, page_map=lib).list_tools())
        self.assertFalse(any("map" in t.name for t in tasks))

    def test_bad_registry_suspends_recording_and_rejects_a_stale_erase(self):
        from contextlib import closing
        lib = self.library()
        lib.register(A).update("Home", 0, HOME)
        lib.register(B, enabled=False).update("Home", 0, HOME)
        viewed = lib.read_page_map()
        visit = ForegroundVisit(lib, A, lib.changed)
        with closing(sqlite3.connect(lib.catalog.path)) as db, db:
            db.execute("DELETE FROM preferences")
        lib.synchronize(force=True)
        self.assertEqual(lib.list_page_maps()["status"], "error")
        self.assertFalse(lib.eligible(A))
        self.assertFalse(visit.update("Late", 0, HOME))
        self.assertFalse(lib.changed.is_set())
        self.assertNotEqual(lib.clear_selected(viewed["map_id"], viewed["revision"]), "cleared")
        self.assertEqual(self.library().list_page_maps()["status"], "error")

    def test_two_launchers_do_not_clear_an_application_enabled_during_confirmation(self):
        one = self.library()
        one.register(A, enabled=False).update("Home", 0, HOME)
        viewed = one.read_page_map()
        two = self.library()
        two.set_enabled(A, True)
        self.assertNotEqual(one.clear_selected(viewed["map_id"], viewed["revision"]), "cleared")
        self.assertTrue(one.eligible(A))
        self.assertEqual(two.read_page_map()["page_count"], 1)

    def test_batch_failure_is_atomic_and_does_not_persist_partial_permissions(self):
        lib = self.library()
        lib.register(A)
        with patch("desktop_core.map_observer.application_info", side_effect=[(B, "B.exe"), ValueError("gone")]):
            with self.assertRaisesRegex(ValueError, "gone"):
                lib.start_many([11, 12])
        self.assertEqual(list(self.library().maps), [A])

    def test_optional_labels_are_bounded_and_never_lift_edit_names(self):
        lib = self.library()
        app = lib.register(A)
        fields = [(("Edit", "id", "Private edit name"), 1), (("Button", "ok", "Save\n   page"), 1),
                  (("Button", "another", "Save page"), 1), (("MenuItem", "d", "d" * 100), 1),
                  (("Button", "z", "other"), 1)]
        app.update("Home", 0, fields)
        result = lib.read_page_map(include_labels=True)
        self.assertEqual(result["pages"][0]["command_labels"], ["Save page", "d"*32])
        self.assertNotIn("Private edit name", json.dumps(result))
        self.assertNotIn("Save page", json.dumps(lib.read_page_map()))
        self.assertNotIn("Save page", json.dumps(lib.list_page_maps()))

    def test_summary_and_large_maps(self):
        lib = self.library()
        atlas = lib.register(A)
        for i in range(240):
            atlas.update(str(i), 0, HOME, OPEN if i % 2 == 1 else None)
        first = lib.read_page_map(limit=100)
        self.assertEqual((first["page_count"], first["edge_count"], first["pair_count"]), (240,239,239))
        self.assertEqual(first["named_routes"], 120)
        self.assertEqual(first["unresolved_routes"], 119)
        self.assertTrue(first["last_seen_ms"])
        self.assertFalse(first["limited"])
        self.assertNotIn("command_labels", first["pages"][0])
        self.assertEqual(lib.read_page_map(include_labels=True)["pages"][0]["command_labels"], ["Open"])
        second = lib.read_page_map(page_id=first["pages"][1]["page_id"])
        self.assertTrue(second["incoming"][0]["command_observed"])
        self.assertGreater(second["incoming"][0]["last_seen_ms"], 0)
        self.assertIsNone(lib.read_page_map(offset=200,limit=100)["next_offset"])

    def test_review_is_local_to_app_and_does_not_change_identity_or_drafts(self):
        lib = self.library()
        atlas = lib.register(A)
        atlas.update("Home", 0, HOME)
        for command in ("first", "second"):
            atlas.update("List", 0, [(("Button", "back", "Return"), 1)],
                         ("pointer_observed", ("Button", command, command.title())))
            atlas.update("Home", 0, HOME)
        for number in (1, 2):
            atlas.update("Tags", 0, [(("Button", "close", f"Tags ({number})"), 1)])
        lib.register(B).update("Tags", 0, [(("Button", "close", "Tags (3)"), 1)])
        self.assertEqual(lib.read_page_map(review=True)["pages"][0]["review"], {})
        prior = lib.read_page_map(app_id=A)
        checked = lib.read_page_map(app_id=A, review=True)
        self.assertEqual(prior["revision"], checked["revision"])
        self.assertNotIn("review", prior["pages"][0])
        home, items, one, two = checked["pages"]
        self.assertTrue(home["review"]["unconfirmed_entry"])
        self.assertEqual(items["review"], {"multiple_entries": True})
        self.assertEqual(one["review"]["similar_counters"], [two["page_id"]])
        self.assertEqual(two["review"]["similar_counters"], [one["page_id"]])
        self.assertEqual(prior, lib.read_page_map(app_id=A))

    def test_review_does_not_merge_distinct_unnamed_controls_or_ordinary_numbers(self):
        lib = self.library()
        atlas = lib.register(A)
        for label in ("New (1)", "New (2)", "Report 1", "Report 2"):
            atlas.break_route()
            atlas.update("List", 0, [(("Button", "" if label.startswith("New") else "id", label), 1)])
        self.assertTrue(all(not v["review"] for v in lib.read_page_map(review=True)["pages"]))

    def test_two_live_observers_have_one_writer_and_resume_after_close(self):
        """Use the real Windows mutex with a simulated foreground and this test's own process handle."""
        arrived = {n: Event() for n in (1, 2)}
        one, two = self.library(False), self.library(False)
        one.observe = two.observe = True

        def sample(visit, handle, pid, stop, **kwargs):
            self.assertEqual(pid, os.getpid())
            visit.state("recording", pid)
            visit.update("Home", 0, HOME)
            arrived[1 if visit.library is one else 2].set()
            stop.wait(6)

        with patch("win32gui.GetForegroundWindow", return_value=7), \
                patch("win32process.GetWindowThreadProcessId", return_value=(0, os.getpid())), \
                patch("desktop_core.map_observer.application_key", return_value=A), \
                patch("desktop_core.map_observer.record_process", side_effect=sample):
            try:
                one.register(A)
                self.assertTrue(arrived[1].wait(3))
                two.register(A)
                until = monotonic() + 2
                while two.read_page_map().get("reason") != "recording_elsewhere" and monotonic() < until:
                    sleep(.02)
                self.assertFalse(arrived[2].is_set())
                self.assertEqual(two.read_page_map().get("reason"), "recording_elsewhere")
                self.assertEqual(two.read_page_map()["page_visits"], 1)
                one.close()
                self.assertTrue(arrived[2].wait(2))
                self.assertEqual(two.read_page_map()["page_visits"], 2)
                self.assertEqual(two.read_page_map()["edge_count"], 0)
            finally:
                one.close()
                two.close()
