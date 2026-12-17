import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.models import Element, Observation
from desktop_core.recipe_desktop import DesktopSession, Dispatch, Review
from desktop_core.recipe_routes import choose_route
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


APP = "a" * 64
OLD, UPGRADED, DETAILS = "1" * 24, "2" * 24, "3" * 24


def node(key, role, label, parent=None):
    return Element(
        key,
        role,
        label,
        (0, 0, 10, 10),
        "uia",
        actions=["invoke", "set_text"],
        parent_id=parent,
        locator={"automation_id": key},
        text_source="control_name",
    )


def view(nodes, page):
    return (
        42,
        Observation("private window title", 300, 200, nodes, {"window_class": "Test"}),
        page,
    )


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = RecipeStore(Path(tmp.name) / "recipes.sqlite3")
        self.service = Recipes(self.store)
        self.desktop = object.__new__(DesktopSession)
        self.desktop.app_id = APP
        self.desktop.snapshot = Mock()
        sent = Dispatch()
        sent.done.set()
        self.desktop.dispatch = Mock(return_value=sent)
        for name, obj in (("native_session", self.desktop), ("application_lock", True)):
            stub = patch(
                "desktop_core.recipes." + name,
                side_effect=lambda *args, value=obj: nullcontext(value),
            )
            stub.start()
            self.addCleanup(stub.stop)
        self.parents = [
            node("orders", "Group", "Orders"),
            node("billing", "Group", "Billing"),
        ]
        self.buttons = [
            node("a", "Button", "Details", "orders"),
            node("b", "Button", "Details", "billing"),
        ]
        self.invoke = {
            "op": "invoke",
            "target": {"role": "Button", "name": "Details"},
            "page_id": OLD,
            "expect": {"kind": "owned_window", "page_id": DETAILS},
        }
        self.req = str(uuid4())

    def verify(self, steps, params=None):
        recipe = Recipe.model_validate(
            {"name": "Order details", "app_id": APP, "steps": steps}
        )
        return asyncio.run(
            self.service.verify_recipe(self.req, 42, 1, recipe, params or {}, 0)
        )

    def test_initial_layout_change_has_both_parent_containers_and_no_progress(self):
        self.desktop.snapshot.return_value = view(self.parents + self.buttons, UPGRADED)
        receipt = self.verify([self.invoke])
        self.assertEqual(
            (receipt["reason"], receipt["next_action"]),
            ("page_changed", "review_evidence"),
        )
        evidence = receipt["evidence"]
        self.assertEqual(
            (
                evidence["provider"],
                evidence["expected_page_id"],
                evidence["current_page_id"],
            ),
            ("uia", OLD, UPGRADED),
        )
        self.assertEqual(evidence["selector"], self.invoke["target"])
        self.assertEqual(
            (evidence["last_verified_step"], evidence["failed_step"]), (None, 1)
        )
        self.assertEqual(evidence["matching_count"], 2)
        self.assertEqual(
            [item["parent"]["name"] for item in evidence["candidates"]],
            ["Orders", "Billing"],
        )
        self.assertFalse(evidence["truncated"])
        self.assertEqual(
            self.store.read_recipes(request_id=self.req)["evidence"], evidence
        )
        self.desktop.snapshot.assert_called_once()
        self.desktop.dispatch.assert_not_called()

    def test_edit_label_and_conflicting_readback_cannot_prove_success(self):
        edit = node("q", "Edit", "REQUESTED")
        self.desktop.snapshot.return_value = view([edit], OLD)
        step = {"op": "set_text", "page_id": OLD, "target": {"role": "Edit", "automation_id": "q"},
                "value_param": "input1"}
        stopped = self.verify([step], {"input1": "REQUESTED"})
        self.assertEqual(stopped["reason"], "field_value_unavailable")
        self.assertNotIn("REQUESTED", str(stopped))
        self.req = str(uuid4())
        edit.text_source = "uia_value"
        edit.text_conflicts = ["another"]
        self.assertEqual(self.verify([step], {"input1": "REQUESTED"})["reason"], "conflicting_values")
        self.assertEqual(self.store.read_recipes()["recipes"], [])

    def test_recipe_context_cannot_list_children_of_a_protected_container(self):
        from desktop_core.recipe_desktop import recipe_context

        box = node("secret", "Pane", "Secret")
        box.locator["protected"] = True
        hidden = node("hidden", "Button", "Do not report", box.id)
        self.desktop.snapshot.return_value = view([box, hidden, self.buttons[0]], OLD)
        with patch("desktop_core.recipe_desktop.native_session", return_value=nullcontext(self.desktop)):
            result = recipe_context(42, 1, actionable_only=False)
        self.assertEqual([item["target"]["automation_id"] for item in result["targets"]], ["a"])
        self.assertNotIn("hidden", str(result))

    def test_later_change_preserves_last_verified_step_and_repeated_request_has_no_actions(
        self,
    ):
        value = "ORDER-PRIVATE"
        field = node("search", "Edit", value)
        field.text_source = "uia_value"
        before = view([field] + self.parents[:1] + self.buttons[:1], OLD)
        self.parents[1].text = "Open " + value
        after = view([field] + self.parents + self.buttons, UPGRADED)
        self.desktop.snapshot.side_effect = [before, before, before, after]
        steps = [
            {
                "op": "set_text",
                "page_id": OLD,
                "target": {"role": "Edit", "automation_id": "search"},
                "value_param": "query",
            },
            self.invoke,
        ]
        first = self.verify(steps, {"query": value})
        evidence = first["evidence"]
        self.assertEqual(first["steps_verified"], 1)
        self.assertEqual(
            (evidence["failed_step"], evidence["last_verified_step"]),
            (2, {"step": 1, "op": "set_text"}),
        )
        self.assertNotIn(value, json.dumps(first))
        self.assertNotIn("name", evidence["candidates"][1]["parent"])
        self.assertEqual(self.store.read_recipes(request_id=self.req), first)
        self.assertEqual(self.verify(steps, {"query": value})["evidence"], evidence)
        self.assertEqual(self.desktop.snapshot.call_count, 4)
        self.desktop.dispatch.assert_called_once()

    def test_same_page_ambiguity_honors_original_within_scope(self):
        duplicate = node("c", "Button", "Details", "orders")
        self.desktop.snapshot.return_value = view(
            self.parents + self.buttons + [duplicate], OLD
        )
        target = {
            **self.invoke["target"],
            "within": {"role": "Group", "automation_id": "orders"},
        }
        receipt = self.verify([{**self.invoke, "target": target}])
        self.assertEqual(receipt["reason"], "ambiguous_control")
        evidence = receipt["evidence"]
        self.assertEqual(evidence["selector"], target)
        self.assertEqual(
            [n["automation_id"] for n in evidence["candidates"]], ["a", "c"]
        )
        self.assertEqual(
            (evidence["current_page_id"], evidence["expected_page_id"]), (OLD, OLD)
        )
        self.desktop.dispatch.assert_not_called()

    def test_data_item_and_protected_ancestor_labels_are_hidden_and_list_is_bounded(
        self,
    ):
        row = node("private-key", "DataItem", "Record value")
        group = node("private-group", "Group", "Customer value", row.id)
        pw = node("private-password", "Pane", "Password label")
        pw.locator["protected"] = True
        children = [
            node("private-" + str(i), "Button", "Details", group.id if i % 2 else pw.id)
            for i in range(10)
        ]
        self.desktop.snapshot.return_value = view([pw, row, group] + children, OLD)
        result = self.verify([self.invoke])
        evidence = result["evidence"]
        self.assertEqual(evidence["matching_count"], 10)
        self.assertTrue(evidence["truncated"])
        self.assertEqual(len(evidence["candidates"]), 8)
        self.assertTrue(
            all(
                set(n) == {"role", "parent"} and set(n["parent"]) == {"role"}
                for n in evidence["candidates"]
            )
        )
        raw = json.dumps(result)
        for text in (
            "private-",
            "Password label",
            "Customer value",
            "Record value",
            "private window title",
        ):
            self.assertNotIn(text, raw)

    def test_mapped_route_recheck_uses_its_own_snapshot(self):
        routes = {
            "source_pages": [OLD, "4" * 24],
            "dest_page_id": DETAILS,
            "order": ["toolbar"],
            "command_name": "Details",
        }
        recipe = Recipe.model_validate(
            {
                "name": "Mapped",
                "app_id": APP,
                "steps": [
                    {**self.invoke, "method": "foreground_click", "routes": routes}
                ],
            }
        )
        for pg, expected in ((OLD, "ambiguous_control"), (UPGRADED, "page_changed")):
            with self.subTest(page=pg):
                self.desktop.snapshot.return_value = view(
                    self.parents + self.buttons, pg
                )
                with (
                    patch("desktop_core.recipe_routes._require_owner"),
                    patch(
                        "desktop_core.recipe_routes._evidence",
                        return_value={"toolbar": {(DETAILS, "")}},
                    ),
                    self.assertRaises(Review) as caught,
                ):
                    choose_route(self.desktop, 42, recipe.steps[0], APP, 1)
                self.assertEqual(caught.exception.reason, expected)
                evidence = caught.exception.evidence
                self.assertEqual(evidence["current_page_id"], pg)
                self.assertEqual(evidence["matching_count"], 2)
                if pg == UPGRADED:
                    self.assertEqual(
                        evidence["expected_page_ids"], routes["source_pages"]
                    )
        self.desktop.dispatch.assert_not_called()
