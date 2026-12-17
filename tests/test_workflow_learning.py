from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from desktop_core.models import Element, Observation
from desktop_core.page_map import PageMap, structure
from desktop_core.recipe_activity import RecordingBoundary, notify_recording
from desktop_core.recipe_desktop import application_lock
from desktop_core.recipe_spec import Recipe
from desktop_core.workflow_learning import SequenceObserver


APP = "c"*64
FIND = ("Button", "find", "Find")
OPEN = ("Button", "open", "Open")
SECRET = "RUNTIME-DO-NOT-PERSIST"


def sample(command, value=None, *, protected=False, duplicate=False):
    role, key, name = command
    items = [Element("btn", role, name, (1, 0, 8, 9), "uia", ["invoke"],
                     locator={"automation_id": key}, text_source="control_name")]
    if duplicate:
        items.append(Element("btn2", role, name, (9, 0, 16, 9), "uia", ["invoke"],
                             locator={"automation_id": key}, text_source="control_name"))
    if value is not None:
        items.append(Element("edit", "Edit", value, (1, 0, 8, 9), "uia", ["set_text"],
                             locator={"automation_id": "q", "protected": protected}, text_source="uia_value"))
    return Observation("mock", 100, 100, items)


def move(atlas, command, via=None, *, hwnd=18, owner=0, signal="invoke_observed", **options):
    obs = sample(command, **options)
    return atlas.update("Demo", owner, structure(obs)[0], (signal, via) if via else None,
                        hwnd=hwnd, observation=obs)


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def opened(self):
        atlas = PageMap(self.directory)
        self.addCleanup(atlas.close)
        atlas.attach(APP)
        return atlas

    def test_repeated_across_relaunch_becomes_parameterized_navigation_only(self):
        for i in (1, 2):
            atlas = self.opened()
            move(atlas, FIND, value="")
            self.assertFalse(move(atlas, FIND, value=SECRET + str(i)))
            move(atlas, OPEN, FIND, signal="invoke_observed" if i == 1 else "pointer_observed")
            move(atlas, ("Button", "close", "Close"), OPEN, hwnd=42, owner=18)
            self.assertEqual(atlas.read_workflow_candidates()["count"], 0 if i == 1 else 3)
            atlas.close()
        atlas = self.opened()
        data = atlas.read_workflow_candidates(limit=1)
        self.assertEqual(data["next_offset"], 1)
        full = data["candidates"][0]
        self.assertEqual((full["observations"], full["parameters"]), (2, ["input1"]))
        rule = Recipe.model_validate(full["draft"])
        self.assertEqual(rule.source, "observation")
        self.assertEqual(rule.steps[1].expect.kind, "page_change")
        self.assertEqual(rule.steps[2].expect.kind, "owned_window")
        self.assertNotIn(SECRET, str(data))
        self.assertNotIn(SECRET.encode(), (self.directory / (APP+".sqlite3")).read_bytes())
        self.assertEqual(atlas.read_workflow_candidates(minimum=3)["count"], 0)
        self.assertFalse((self.directory / "recipes.sqlite3").exists())

    def test_back_to_list_keeps_the_next_complete_two_step_path(self):
        atlas = self.opened()
        back = ("Button", "back", "Back to list")
        move(atlas, FIND)
        for source, destination in [(FIND, OPEN), (OPEN, back), (back, FIND),
                                    (FIND, OPEN), (OPEN, back)]:
            move(atlas, destination, source)
        runs = [item for item in atlas.read_workflow_candidates()["candidates"]
                if item["transitions"] > 1]
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["observations"], 2)
        self.assertTrue(runs[0]["requires_verification"])
        self.assertEqual([step["target"]["name"] for step in runs[0]["draft"]["steps"]], ["Find", "Open"])
        self.assertEqual(atlas.read_page_map()["edge_count"], 3)

    def test_repeated_navigation_never_proposes_a_cycle(self):
        atlas = self.opened()
        move(atlas, FIND)
        for _ in range(5):
            move(atlas, OPEN, FIND)
            move(atlas, FIND, OPEN)
        candidates = atlas.read_workflow_candidates()["candidates"]
        self.assertEqual(len(candidates), 2)
        self.assertTrue(all(row["transitions"] == 1 and row["observations"] == 5 for row in candidates))

    def test_weak_and_separate_sessions_never_make_a_longer_sequence(self):
        atlas = self.opened()
        for _ in range(3):
            move(atlas, FIND)
            move(atlas, OPEN, FIND)
            atlas.break_route()
            move(atlas, OPEN)
            move(atlas, ("Button", "close", "Close"), OPEN)
            move(atlas, FIND, OPEN, signal="focus_observed")
        result = atlas.read_workflow_candidates()
        self.assertEqual(result["count"], 2)
        self.assertEqual([item["transitions"] for item in result["candidates"]], [1, 1])
        self.assertEqual(atlas.read_workflow_candidates(map_id="old")["status"], "selection_changed")

    def test_foreign_window_and_protected_edit_are_not_learned(self):
        atlas = self.opened()
        for _ in range(2):
            atlas.break_route()
            move(atlas, FIND, value="", protected=True)
            move(atlas, FIND, value=SECRET, protected=True)
            move(atlas, OPEN, FIND)
            move(atlas, FIND, OPEN, hwnd=99, owner=77)
        candidates = atlas.read_workflow_candidates()["candidates"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["parameters"], [])
        self.assertNotIn(SECRET, str(candidates))

    def test_different_destinations_need_independent_evidence(self):
        atlas = self.opened()
        for i in range(4):
            atlas.break_route()
            move(atlas, FIND)
            move(atlas, OPEN if i < 2 else ("Button", "empty", "Empty"), FIND)
            data = atlas.read_workflow_candidates()
            if i == 2:
                self.assertEqual(data["candidates"][0].get("reason"), "branch_needs_review")
        self.assertEqual(data["count"], 1)
        draft = Recipe.model_validate(data["candidates"][0]["draft"])
        self.assertTrue(draft.has_branches())
        self.assertEqual(len(draft.steps[0].expect.cases), 2)

    def test_later_intermediate_view_suspends_only_the_suspect_command(self):
        atlas = self.opened()
        done, wait = ("Button", "ok", "Finish"), ("Button", "wait", "Review")
        for _ in range(3):
            atlas.break_route()
            move(atlas, FIND)
            source = atlas.previous
            move(atlas, done, FIND)
            dest = atlas.previous
            move(atlas, OPEN, done)
        before = atlas.read_workflow_candidates()
        self.assertTrue(all("draft" in row for row in before["candidates"]))
        self.assertEqual(atlas.read_page_map(dest, review=True)["page"]["review"], {})
        atlas.close()
        atlas = self.opened()
        for _ in range(2):
            atlas.break_route()
            move(atlas, FIND)
            move(atlas, wait, FIND, signal="pointer_observed")
            middle = atlas.previous
            move(atlas, done)
        default = atlas.read_page_map(dest)
        self.assertNotIn("review", default["page"])
        self.assertNotIn("possible_intermediate_pages", default["incoming"][0])
        detail = atlas.read_page_map(dest, review=True)
        self.assertEqual(detail["page"]["visits"], 5)
        self.assertTrue(detail["page"]["review"]["possible_skipped_page"])
        direct, silent = detail["incoming"]
        self.assertEqual((direct["from"], direct["visits"]), (source, 3))
        self.assertEqual(direct["possible_intermediate_pages"], [middle])
        self.assertNotIn("possible_intermediate_pages", silent)
        direct["possible_intermediate_pages"].clear()
        self.assertEqual(atlas.read_page_map(dest, review=True)["incoming"][0]["possible_intermediate_pages"],
                         [middle])
        suggestions = atlas.read_workflow_candidates()["candidates"]
        blocked = [row for row in suggestions if row.get("reason") == "possible_skipped_page"]
        self.assertEqual(len(blocked), 3)
        self.assertTrue(all("draft" not in row and row["possible_intermediate_pages"] == [middle]
                            and row["step"] == 1 for row in blocked))
        safe = [row for row in suggestions if "draft" in row]
        self.assertEqual([row["path"][0]["src"] for row in safe], [dest])
        self.assertEqual(atlas.read_page_map()["revision"], default["revision"])

    def test_manual_path_or_different_command_does_not_imply_missing_page(self):
        atlas = self.opened()
        outcome = ("Button", "done", "Finish")
        move(atlas, FIND)
        move(atlas, OPEN, FIND)
        move(atlas, outcome, OPEN)
        dest = atlas.previous
        atlas.break_route()
        move(atlas, FIND)
        move(atlas, outcome, FIND)
        atlas.break_route()
        move(atlas, OPEN)
        move(atlas, outcome)
        self.assertNotIn("possible_skipped_page", atlas.read_page_map(dest, review=True)["page"]["review"])
        atlas.break_route()
        move(atlas, FIND)
        move(atlas, ("Button", "alt", "Other"), ("Button", "other", "Find"))
        move(atlas, outcome)
        self.assertNotIn("possible_skipped_page", atlas.read_page_map(dest, review=True)["page"]["review"])

    def test_review_result_bound_and_invalidation(self):
        atlas = self.opened()
        outcome = ("Button", "done", "Finish")
        move(atlas, FIND)
        move(atlas, outcome, FIND)
        dest = atlas.previous
        for i in range(9):
            atlas.break_route()
            move(atlas, FIND)
            move(atlas, ("Button", str(i), "Wait"), FIND)
            move(atlas, outcome)
        info = atlas.read_page_map(dest, review=True)
        self.assertEqual(len(info["incoming"][0]["possible_intermediate_pages"]), 4)
        self.assertEqual(atlas.clear_selected(atlas.map_id, info["revision"]), "cleared")
        move(atlas, FIND)
        move(atlas, outcome, FIND)
        self.assertEqual(atlas.read_page_map(dest, review=True)["page"]["review"], {})

    def test_duplicates_and_unsupported_sources_never_become_runnable(self):
        atlas = self.opened()
        for _ in range(2):
            atlas.break_route()
            move(atlas, FIND, duplicate=True)
            move(atlas, OPEN, FIND)
        result = atlas.read_workflow_candidates()["candidates"][0]
        self.assertEqual(result["reason"], "ambiguous_command")
        self.assertNotIn("draft", result)

    def test_old_maps_keep_routes_without_reconstructing_a_history(self):
        atlas = self.opened()
        move(atlas, FIND)
        move(atlas, OPEN, FIND)
        atlas.close()
        db = sqlite3.connect(self.directory / (APP+".sqlite3"))
        try:
            with db:
                db.execute("DROP TABLE patterns")
                db.execute("PRAGMA user_version=1")
        finally:
            db.close()
        reopened = self.opened()
        self.assertEqual(reopened.read_page_map()["edge_count"], 1)
        self.assertEqual(reopened.read_workflow_candidates()["count"], 0)

    def test_trajectory_length_is_bounded(self):
        learner = SequenceObserver()
        for n in range(12):
            page = str(n)
            obs = sample(FIND)
            suffixes = learner.sample(8, 0, obs, structure(obs)[0], page, "invoke_observed", {"role": "Button", "name": "Find"})
        self.assertEqual([len(item) for item in suffixes], [4, 3, 2, 1])

    def test_recorder_excludes_an_ongoing_replay_and_between_sample_pulse(self):
        key = uuid4().hex
        boundary = RecordingBoundary(key)
        self.addCleanup(boundary.close)
        with patch("desktop_core.recipe_activity.monotonic", return_value=10.0) as now:
            self.assertFalse(boundary.skip_sample())
            with application_lock(key) as acquired:
                self.assertTrue(acquired)
                self.assertTrue(boundary.skip_sample())
                now.return_value = 15
                self.assertTrue(boundary.skip_sample())
            now.return_value = 15.3
            self.assertTrue(boundary.skip_sample())
            now.return_value = 16
            notify_recording(key + "other")
            self.assertFalse(boundary.skip_sample())
            notify_recording(key)
            self.assertTrue(boundary.skip_sample())
            now.return_value = 17
            self.assertFalse(boundary.skip_sample())

    def test_limited_map_warns_when_reviewing_existing_draft(self):
        atlas = self.opened()
        for _ in range(2):
            atlas.break_route()
            move(atlas, FIND)
            move(atlas, OPEN, FIND)
        atlas.store.db.execute("UPDATE state SET limited=1")
        data = atlas.read_workflow_candidates()
        self.assertEqual(data["candidates"][0]["warning"], "map_incomplete")
        self.assertTrue(data["candidates"][0]["requires_verification"])
