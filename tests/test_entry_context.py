"""Additional evidence never supplies an execution selector or a guessed label."""
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from desktop_core.entry_context import entry_context, entry_key, entry_label, heading_candidate, matches_heading
from desktop_core.map_library import MapLibrary
from desktop_core.map_observer import confirmed_view
from desktop_core.models import Element, Observation, digest
from desktop_core.page_map import PageMap


APP, OTHER = "a"*64, "b"*64
WORK = ("Button", "work", "Work notes")
PRIVATE = ("Button", "local", "Personal notes")
CLOSE = ("Button", "return", "Close notebook")
HOME = sorted(((WORK, 1), (PRIVATE, 1)))
RETURN = [(CLOSE, 1)]
SOURCE = (11, "Window", tuple(HOME))


def scene():
    return Observation("demo", 410, 410, [
        Element("root", "Window", "", (0, 0, 410, 410), "uia"),
        Element("pane", "Pane", "", (8, 31, 402, 402), "uia", parent_id="root"),
        Element("title", "Text", "", (28, 46, 378, 73), "uia", parent_id="pane"),
        Element("command", "Button", "Close notebook", (28, 83, 358, 117), "uia",
                parent_id="pane", text_source="control_name", locator={"automation_id": "return"}),
        Element("text", "Text", "", (50, 86, 240, 99), "uia", parent_id="command")
    ], {"window_class": "Window", "origin_screen_pixels": [-420, 50]})


def arrive(atlas, command, *, matched=True):
    data = scene()
    if matched:
        data.metadata["entry_match"] = digest(command[2])
    atlas.update("Window", 0, RETURN, ("pointer_observed", command), hwnd=11, observation=data)
    return atlas.previous


def home(atlas):
    atlas.update("Window", 0, HOME, ("pointer_observed", CLOSE), hwnd=11, observation=scene())
    return atlas.previous


class ComparisonTests(unittest.TestCase):
    def test_only_recent_unique_identified_commands(self):
        hint = (7., "pointer_observed", WORK)
        self.assertEqual(entry_label(hint, SOURCE, 11, 7.4), WORK[2])
        for invalid in (None, (5., "pointer_observed", WORK), (8., "pointer_observed", WORK),
                        (7., "focus_observed", WORK), (7., "pointer_observed", CLOSE),
                        (7., "window_sequence", None)):
            self.assertFalse(entry_label(invalid, SOURCE, 11, 7.2))
        self.assertFalse(entry_label(hint, SOURCE, 12, 7.4))
        for duplicate in (WORK, ("Button", "alternate", WORK[2]), ("Button", WORK[1], "Else")):
            self.assertFalse(entry_label(hint, (11, "Window", ((WORK, 1), (duplicate, 1))), 11, 7.4))
        for name in ("A"*73, "", "100", "A\nB", " Name"):
            key = ("Button", "test", name)
            current = (11, "Window", ((key, 1),))
            self.assertFalse(entry_label((7., "pointer_observed", key), current, 11, 7.4))

    def test_single_header_and_explicit_parent_required(self):
        self.assertEqual(heading_candidate(scene()).id, "title")
        for role in ("DataGrid", "Button", "Edit", "Document", "ComboBox", "List", "Tree", "Custom"):
            obs = scene()
            obs.elements[1].role = role
            self.assertIsNone(heading_candidate(obs))
        for prop, value in (("parent_id", "title"), ("parent_id", None), ("parent_id", "missing"),
                            ("box", (0, 90, 100, 130)), ("locator", {"protected": True})):
            obs = scene()
            setattr(obs.elements[2], prop, value)
            self.assertIsNone(heading_candidate(obs))
        obs = scene()
        second = deepcopy(obs.elements[2])
        second.id = "alt"
        obs.elements.append(second)
        self.assertIsNone(heading_candidate(obs))
        obs = scene()
        obs.elements[1].locator["protected"] = True
        self.assertIsNone(heading_candidate(obs))
        obs = scene()
        obs.metadata["window_class"] = "#32770"
        self.assertIsNone(heading_candidate(obs))

    def test_provider_gets_only_the_previously_observed_command(self):
        element = SimpleNamespace(CurrentProcessId=17, CurrentIsPassword=False, CurrentIsOffscreen=False,
                                  CurrentControlType=9, CurrentBoundingRectangle=SimpleNamespace(
                                      left=-392, top=96, right=-42, bottom=123), FindFirst=Mock(return_value=True))
        resolve = Mock(return_value=element)
        with patch("pywinauto.uia_defines.IUIA") as api:
            uia = api.return_value
            uia.known_control_types = {"Text": 9}
            self.assertTrue(matches_heading(scene(), 17, WORK[2], resolve))
            resolve.assert_called_once_with("title")
            uia.build_condition.assert_called_once_with(process=17, title=WORK[2], control_type="Text")
            element.FindFirst.assert_called_once_with(uia.UIA_dll.TreeScope_Element, uia.build_condition.return_value)
            for prop, value in (("CurrentIsPassword", True), ("CurrentIsOffscreen", True), ("CurrentProcessId", 16),
                                ("CurrentControlType", 8)):
                with patch.object(element, prop, value):
                    self.assertFalse(matches_heading(scene(), 17, WORK[2], resolve))
            element.CurrentBoundingRectangle.left += 1
            self.assertFalse(matches_heading(scene(), 17, WORK[2], resolve))
            self.assertEqual(element.FindFirst.call_count, 1)
            self.assertFalse(matches_heading(scene(), 17, "", resolve))
            self.assertFalse(matches_heading(scene(), 17, WORK[2], Mock(side_effect=RuntimeError)))

    def test_two_agreements_required_and_disabled_by_default(self):
        backend = Mock(hwnd=11, pid=17)
        with patch("desktop_core.map_observer.matches_heading") as compare:
            backend.observe.side_effect = [scene(), scene()]
            result = confirmed_view(backend, SOURCE, lambda: True)
            self.assertNotIn("entry_match", result[0].metadata)
            compare.assert_not_called()
            for both in ([True, False], [False, True], [False, False], [True, True]):
                backend.observe.side_effect = [scene(), scene()]
                compare.side_effect = both
                obs = confirmed_view(backend, SOURCE, lambda: True, still_current=lambda: True, heading=WORK[2])[0]
                self.assertEqual("entry_match" in obs.metadata, all(both))
            via = {"name": WORK[2], "role": "Button", "automation_id": WORK[1]}
            self.assertEqual(entry_context("new", "old", "pointer_observed", via, obs), entry_key("new", WORK[2]))
            self.assertFalse(entry_context("old", "old", "pointer_observed", via, obs))
            self.assertFalse(entry_context("new", "old", "focus_observed", via, obs))
            self.assertFalse(entry_context("new", "old", "invoke_observed", {**via, "name": PRIVATE[2]}, obs))


class LocalEvidenceTests(unittest.TestCase):
    def library(self, folder):
        lib = MapLibrary(folder, remember=True, observe=False)
        self.addCleanup(lib.close)
        lib.resume_saved()
        return lib

    def test_consent_is_per_app_revocable_and_off_on_downgrade(self):
        with TemporaryDirectory() as folder, patch("desktop_core.map_catalog.read_setting", return_value=""):
            a = self.library(folder)
            a.register(APP)
            a.register(OTHER)
            self.assertFalse(a.checks_headings(APP))
            a.set_heading_check(APP, True)
            b = self.library(folder)
            self.assertTrue(b.checks_headings(APP))
            self.assertFalse(b.checks_headings(OTHER))
            b.pause_all(True)
            self.assertFalse(b.checks_headings(APP))
            a.synchronize(force=True)
            self.assertFalse(a.checks_headings(APP))
            b.pause_all(False)
            b.register(APP)
            self.assertTrue(b.checks_headings(APP))
            b.set_heading_check(APP, False)
            self.assertFalse(b.checks_headings(APP))
            b.set_heading_check(APP, True)
            b.forget(APP)
            b.register(APP)
            self.assertFalse(b.checks_headings(APP))
            b.set_heading_check(APP, True)
            with self.assertRaises(ValueError):
                b.set_heading_check(APP, 1)
            with sqlite3.connect(b.catalog.path) as db:
                db.execute("UPDATE preferences SET revision=revision+1")
            db.close()
            b.synchronize(force=True)
            self.assertFalse(b.checks_headings(APP))
            b.close()
            a.close()

    def test_history_separate_without_changing_selectors_and_review_only(self):
        with TemporaryDirectory() as folder:
            atlas = PageMap(folder)
            atlas.attach(APP)
            start = home(atlas)
            seen = set()
            for cmd in (WORK, PRIVATE, WORK, PRIVATE):
                seen.add(arrive(atlas, cmd))
                self.assertEqual(home(atlas), start)
            self.assertEqual(len(seen), 1)
            end = seen.pop()
            old = atlas.read_page_map(end)
            self.assertNotIn("entry_contexts", old["incoming"][0])
            self.assertEqual(old["page"]["visits"], 4)
            graph = atlas.read_page_map(review=True, include_labels=True)
            self.assertEqual(graph["page_count"], 2)
            end_info = next(p for p in graph["pages"] if p["page_id"] == end)
            self.assertEqual(end_info["review"]["distinct_entries"], 2)
            self.assertEqual({e["command"] for e in end_info["entry_labels"]}, {WORK[2], PRIVATE[2]})
            self.assertNotIn("entry_labels", atlas.read_page_map(end, review=True)["page"])
            origins = atlas.read_page_map(start, review=True)["incoming"][0]["entry_contexts"]
            self.assertEqual({e["source_entry"] for e in origins}, {entry_key(end, x[2]) for x in (WORK, PRIVATE)})
            self.assertEqual({e["visits"] for e in origins}, {2})
            choices = atlas.read_workflow_candidates()["candidates"]
            self.assertTrue(choices)
            self.assertTrue(all(x.get("reason") == "distinct_entries" and "draft" not in x for x in choices))
            atlas.close()
            self.assertEqual(len(list(Path(folder).glob("*.sqlite3"))), 1)
            atlas = PageMap(folder)
            atlas.attach(APP)
            self.assertEqual(atlas.read_page_map(start, review=True)["incoming"][0]["entry_contexts"], origins)
            self.assertFalse(atlas.arrival)
            rev = atlas.read_page_map()["revision"]
            self.assertEqual(atlas.clear_selected(atlas.map_id, rev), "cleared")
            self.assertEqual(atlas.store.db.execute("SELECT COUNT(*) FROM route_contexts").fetchone()[0], 0)
            atlas.close()

    def test_no_match_no_implicit_label_and_no_interrupted_origin(self):
        atlas = PageMap()
        self.addCleanup(atlas.close)
        start = home(atlas)
        end = arrive(atlas, WORK)
        atlas.break_route()
        home(atlas)
        arrive(atlas, PRIVATE, matched=False)
        home(atlas)
        info = atlas.read_page_map(end, review=True)
        self.assertNotIn("distinct_entries", info["page"]["review"])
        self.assertNotIn("entry_contexts", info["incoming"][1])
        self.assertNotIn("entry_contexts", atlas.read_page_map(start, review=True)["incoming"][0])
        query = atlas.store.db.execute("SELECT * FROM route_contexts")
        raw = json.dumps([dict(r) for r in query])
        self.assertNotIn(WORK[2], raw)
        self.assertNotIn(PRIVATE[2], raw)

    def test_counter_families_are_annotated_without_coalescing_ids(self):
        atlas = PageMap()
        self.addCleanup(atlas.close)
        for i in range(1, 10):
            atlas.update("Notes", 0, [(("Button", "tag", f"Open ({i})"), 1)])
        atlas.update("Notes", 0, [(("Button", "room", "Open (99)"), 1)])
        public = atlas.read_page_map()
        self.assertEqual(public["page_count"], 10)
        self.assertFalse(any("counter_family" in p for p in public["pages"]))
        rows = atlas.read_page_map(review=True)["pages"]
        self.assertNotIn("counter_family", rows[-1])
        self.assertEqual({p["counter_family"]["variants"] for p in rows[:-1]}, {9})
        self.assertEqual({p["counter_family"]["visits"] for p in rows[:-1]}, {9})
        self.assertEqual(len({p["counter_family"]["family_id"] for p in rows[:-1]}), 1)
