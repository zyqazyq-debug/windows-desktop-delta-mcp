from contextlib import nullcontext
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from pydantic import ValidationError

from desktop_core.models import Element, Observation, digest
from desktop_core.recipe_activity import RecipeActivity
from desktop_core.recipe_branch import before_branch, continuation_guard, wait_branch
from desktop_core.recipe_desktop import DesktopSession, Dispatch, Review
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


APP = "a" * 64
HOME, A, B, C = [str(n) * 24 for n in range(1, 5)]
BUTTON = {"role": "Button", "name": "Next"}
GUARD = {"role": "Text", "automation_id": "ok"}


def branch(src, cases):
    return {"op": "invoke", "target": BUTTON, "page_id": src, "expect": {"kind": "branch", "cases": cases}}


def view(*markers):
    button = Element("next", "Button", "Next", (0, 0, 2, 2), "uia", ["invoke"], text_source="control_name")
    return Observation("mock", 20, 20, [button] + [
        Element(key, "Text", "SENSITIVE-IDENTIFIER", (0, 0, 2, 2), "uia", locator={"automation_id": key})
        for key in markers])


def candidate():
    return {"name": "Lookup", "app_id": APP, "steps": [
        branch(HOME, [
            {"name": "first", "page_id": A, "marker": GUARD, "next_step": 2},
            {"name": "second", "page_id": A, "marker": {**GUARD, "automation_id": "second"}, "next_step": 2},
            {"name": "empty", "page_id": B, "next_step": "end"},
        ]),
        branch(A, [{"name": "left", "page_id": B, "next_step": "end"},
                   {"name": "right", "page_id": C, "next_step": "end"}]),
    ]}


class Scene(DesktopSession):
    def __init__(self):
        self.app_id = APP
        self.actions = []
        self.views = ()

    def snapshot(self, hwnd, *args):
        return (hwnd, *self.scene)

    def dispatch(self, hwnd, obs, node, *args, **kwargs):
        kwargs["before_send"]()
        self.actions.append(hwnd)
        self.scene = next(self.views)
        ticket = Dispatch()
        ticket.done.set()
        return ticket

    def owned(self, hwnd):
        return set()


class QueryFlowTests(unittest.TestCase):
    def setUp(self):
        self.recipe = Recipe.model_validate(candidate())
        self.scene = Scene()
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = RecipeStore(Path(tmp.name) / "recipes.sqlite3")
        self.executor = Recipes(self.store)
        for name, value in [("desktop_core.recipes.native_session", nullcontext(self.scene)),
                            ("desktop_core.recipe_branch.sleep", None)]:
            p = patch(name, return_value=value)
            p.start()
            self.addCleanup(p.stop)

    def execute(self, views, path=None, uid=None):
        self.scene.views = iter(views)
        self.scene.scene = (view(), HOME)
        return self.executor._run("run" if path is None else "verify", uid or str(uuid4()),
                                  18, 6, self.recipe, {}, 600, verify_path=path)

    def test_verified_paths_do_not_authorize_new_combinations(self):
        first = self.execute([(view("ok"), A), (view(), B)], ["first", "left"])
        second = self.execute([(view("second"), A), (view(), C)], ["second", "right"])
        self.assertEqual(first["status"], "verified")
        self.assertEqual(first["recipe_id"], second["recipe_id"])
        self.executor = Recipes(RecipeStore(self.store.path))
        unknown = self.execute([(view("ok"), A), (view(), C)])
        self.assertEqual(unknown["reason"], "branch_not_verified")
        self.assertEqual(len(self.store.read_recipes(recipe_id=first["recipe_id"])["verified_paths"]), 2)
        self.assertEqual(self.execute([(view("ok"), A), (view(), B)])["status"], "verified")
        self.assertNotIn(b"SENSITIVE-IDENTIFIER", self.store.path.read_bytes())

    def test_verification_path_errors_before_dispatch_and_after_real_observation(self):
        for path in ([], ["first"], ["first", "bad"], ["empty", "left"]):
            with self.assertRaisesRegex(ValueError, "invalid_verification_path"):
                self.execute([], path)
        self.assertEqual(self.scene.actions, [])
        stopped = self.execute([(view("ok"), A)], ["empty"])
        self.assertEqual(stopped["reason"], "verification_path_mismatch")
        self.assertEqual(self.scene.actions, [18])
        self.assertEqual(self.store.read_recipes()["recipes"], [])

    def test_short_path_can_bind_and_same_uuid_cannot_reenter(self):
        key = str(uuid4())
        result = self.execute([(view(), B)], ["empty"], key)
        self.assertEqual(result["steps_verified"], 1)
        binding = self.store.bind_recipe_variant("lookup", key)
        self.assertEqual(binding["status"], "bound")
        self.assertTrue(self.execute([], ["empty"], key)["existing_request"])
        self.assertEqual(self.execute([], ["first", "left"], key)["status"], "request_conflict")
        self.assertEqual(self.scene.actions, [18])
        stopped = self.execute([(view("second"), A)])
        self.assertEqual(stopped["reason"], "branch_not_verified")
        self.assertEqual(self.scene.actions, [18, 18])

    def test_owned_window_and_ambiguous_modal(self):
        plan = candidate()
        plan["steps"][0]["expect"]["cases"][2]["scope"] = "owned_window"
        step = Recipe.model_validate(plan).steps[0]
        desktop = Mock()
        desktop.owned.return_value = {23}
        desktop.snapshot.return_value = (23, view(), B)
        hwnd, choice = wait_branch(desktop, 18, step, {}, .5)
        self.assertEqual((hwnd, choice.name), (23, "empty"))
        desktop.owned.return_value = {23, 27}
        with self.assertRaisesRegex(Review, "ambiguous_owned_window"):
            wait_branch(desktop, 18, step, {}, .5)
        with self.assertRaisesRegex(Review, "unexpected_owned_window"):
            before_branch(step.expect, view(), {23}, HOME, {}, "uia")
        with self.assertRaisesRegex(Review, "effect_already"):
            before_branch(step.expect, view("ok"), set(), A, {}, "uia")

    def test_ambiguous_or_changed_marker_stops(self):
        data = self.execute([(view("ok", "second"), A)], ["first", "left"])
        self.assertEqual(data["reason"], "ambiguous_branch")
        self.assertEqual(data["evidence"]["matched_cases"], ["first", "second"])
        guard = continuation_guard(self.recipe, {"step": 2, "branch_choices": [
            {"step": 1, "next_step": 2, "case": "first", "scope": "same_window"}]}, {})
        with self.assertRaisesRegex(Review, "branch_changed"):
            guard(view("second"), A)
        self.assertNotIn("SENSITIVE-IDENTIFIER", str(data))

    def test_invalid_graph_and_old_hash(self):
        original = {"name": "Old", "app_id": APP, "steps": [{"op": "set_text", "provider": "uia",
                    "target": {"role": "Edit", "name": "Query"}, "value_param": "q", "page_id": HOME}]}
        self.assertEqual(digest(original), digest(Recipe.model_validate(original).model_dump(exclude_none=True)))
        for updates in ({"next_step": 1}, {"next_step": 5}, {"name": "second"}, {"page_id": C}, {"marker": None}):
            obj = deepcopy(candidate())
            obj["steps"][0]["expect"]["cases"][0].update(updates)
            with self.assertRaises(ValidationError):
                Recipe.model_validate(obj)

    def test_service_stop_between_steps_blocks_second_invoke_and_retry(self):
        stop = Event()
        self.executor.activity = RecipeActivity(stop)
        first = self.scene.dispatch

        def stop_after_first(*args, **kwargs):
            ticket = first(*args, **kwargs)
            self.assertEqual(self.executor.activity.snapshot(), (1, 1))
            stop.set()
            return ticket

        with patch.object(self.scene, "dispatch", side_effect=stop_after_first):
            uid = str(uuid4())
            stopped = self.execute([(view("ok"), A)], ["first", "left"], uid)
        self.assertEqual((stopped["reason"], stopped["steps_verified"]), ("service_stopped", 1))
        self.assertEqual(self.executor.activity.snapshot(), (0, 0))
        stop.clear()
        self.assertTrue(self.execute([], ["first", "left"], uid)["existing_request"])
        self.assertEqual(self.scene.actions, [18])

    def test_blank_identifier_cannot_dispatch_query(self):
        plan = candidate()
        plan["steps"][0]["expect"]["cases"][0]["equals_param"] = "order"
        rule = Recipe.model_validate(plan)
        with self.assertRaisesRegex(ValueError, "empty_identity"):
            self.executor._run("verify", str(uuid4()), 18, 6, rule, {"order": "  "}, 500,
                               verify_path=["first", "left"])
        self.assertEqual(self.scene.actions, [])

    def test_powershell_demo_template_matches_the_tested_query_rule(self):
        from examples.run_query_smoke import query_recipe

        file = Path(__file__).resolve().parents[1] / "examples/OrderLookup.template.json"
        data = file.read_text(encoding="utf-8").replace("@app_id@", APP)
        pages = {}
        for i, name in enumerate(("home", "one", "multi", "upgraded", "empty", "prompt", "loading"), 1):
            pages[name] = str(i)*24
            data = data.replace("@" + name + "@", pages[name])
        draft = json.loads(data)
        self.assertEqual(draft, query_recipe(APP, pages))
        self.assertEqual(Recipe.model_validate(draft).trace(["upgraded"]), [1, 2, 6, 7])
