import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.recipe_desktop import Dispatch
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


APP, OLD, NEW, DEST = "a" * 64, "1" * 24, "2" * 24, "3" * 24
TASK = "orders.details"


class RecipeVariantTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RecipeStore(Path(temp.name) / "recipes.sqlite3")
        self.service = Recipes(self.store)
        self.page = OLD
        self.desktop = Mock(app_id=APP)
        self.desktop.snapshot.side_effect = lambda *args: (78, None, self.page)
        self.desktop.stable_snapshot.side_effect = self.desktop.snapshot.side_effect
        self.desktop.target.return_value = (78, None, Mock(id="filter"))
        self.ticket = Dispatch()
        self.ticket.done.set()
        self.desktop.dispatch.return_value = self.ticket
        self.open_session = patch("desktop_core.recipes.native_session", return_value=nullcontext(self.desktop))
        self.native = self.open_session.start()
        self.addCleanup(self.open_session.stop)
        self.params = {"query": "sample"}

    def verify(self, page, name="Order query"):
        self.page = page
        recipe = Recipe.model_validate({"app_id": APP, "name": name, "steps": [
            {"op": "set_text", "target": {"role": "Edit", "automation_id": "filter"},
             "value_param": "query", "page_id": page},
        ]})
        request = str(uuid4())
        proof = asyncio.run(self.service.verify_recipe(request, 78, 9, recipe, self.params, 0))
        self.assertEqual(proof["status"], "verified")
        return proof

    def select(self, page, provider="uia", task=TASK):
        self.page = page
        return asyncio.run(self.service.select_recipe_variant(task, 78, 9, provider=provider))

    def run_guarded(self, binding, request, **selection):
        return asyncio.run(self.service.run_recipe(
            request, 78, 9, binding["recipe_id"], self.params, 0,
            selection.get("task_key", binding["task_key"]), selection.get("page_id", binding["page_id"])
        ))

    def test_verified_variants_survive_reopen_and_only_match_exact_scope(self):
        proofs = [self.verify(page) for page in (OLD, NEW)]
        for proof in proofs:
            first = self.store.bind_recipe_variant(TASK, proof["request_id"])
            self.assertEqual(first["status"], "bound")
            self.assertEqual(first, self.store.bind_recipe_variant(TASK, proof["request_id"]))
        self.service = Recipes(RecipeStore(self.store.path))
        for page, proof in zip((NEW, OLD), reversed(proofs)):
            chosen = self.select(page)
            self.assertEqual((chosen["status"], chosen["recipe_id"]), ("matched", proof["recipe_id"]))
            self.assertEqual(self.store.read_recipes(recipe_id=proof["recipe_id"])["variants"], [{
                "task_key": TASK, "provider": "uia", "page_id": page, "verification_request_id": proof["request_id"]
            }])
        for selection in ((DEST,), (OLD, "win32"), (OLD, "uia", "another task")):
            self.assertEqual(self.select(*selection)["status"], "no_match")
        self.desktop.app_id = "b" * 64
        self.assertEqual(self.select(OLD)["status"], "no_match")
        self.assertEqual(self.desktop.dispatch.call_count, 2)

    def test_inactive_database_is_read_only_and_binding_upgrades_after_check(self):
        self.assertEqual(self.select(OLD)["status"], "no_match")
        self.assertFalse(self.store.path.exists())
        proof = self.verify(OLD)
        before = self.store.path.read_bytes()
        self.assertEqual(self.select(OLD)["status"], "no_match")
        self.assertEqual(self.store.read_recipes(recipe_id=proof["recipe_id"])["variants"], [])
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertEqual(self.store.bind_recipe_variant(TASK, str(uuid4()))["status"], "not_verified")
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
        self.store.bind_recipe_variant(TASK, proof["request_id"])
        with closing(sqlite3.connect(self.store.path)) as db:
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
        self.assertEqual(self.store.read_recipes(request_id=proof["request_id"]), proof)

    def test_historical_plain_verification_can_bind_without_reverification(self):
        verified = self.verify(OLD)
        with closing(sqlite3.connect(self.store.path)) as db, db:
            db.execute("DROP TABLE route_proofs")
            db.execute("PRAGMA user_version=1")
        before = self.store.path.read_bytes()
        self.assertEqual(self.select(OLD)["status"], "no_match")
        self.assertEqual(self.store.read_recipes(request_id=verified["request_id"]), verified)
        self.assertEqual(self.store.path.read_bytes(), before)
        result = self.store.bind_recipe_variant(TASK, verified["request_id"])
        self.assertEqual((result["status"], result["page_id"], result["recipe_id"]),
                         ("bound", OLD, verified["recipe_id"]))
        self.assertEqual(self.desktop.dispatch.call_count, 1)

    def test_conflicting_bindings_are_atomic(self):
        first, second = self.verify(OLD), self.verify(OLD, "Alternate rule")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda p: self.store.bind_recipe_variant(TASK, p["request_id"]), (first, second)))
        self.assertEqual({v["status"] for v in results}, {"bound", "binding_conflict"})
        selected = self.select(OLD)
        self.assertTrue(all(v["recipe_id"] == selected["recipe_id"] for v in results))
        self.assertEqual(len(self.store.read_recipes()["recipes"]), 2)

    def test_guard_rejects_layout_drift_and_repeat_uses_original_receipt(self):
        first = self.verify(OLD)
        binding = self.store.bind_recipe_variant(TASK, first["request_id"])
        request = str(uuid4())
        receipt = self.run_guarded(binding, request)
        self.assertEqual((receipt["status"], receipt["variant_task_key"], receipt["variant_page_id"]),
                         ("verified", TASK, OLD))
        self.page = NEW
        self.native.reset_mock()
        self.assertTrue(self.run_guarded(binding, request)["existing_request"])
        wrong_task = self.run_guarded(binding, request, task_key="different")
        self.assertEqual(wrong_task["status"], "request_conflict")
        self.native.assert_not_called()
        stopped = self.run_guarded(binding, str(uuid4()))
        self.assertEqual((stopped["reason"], stopped["phase"]), ("page_changed", "not_dispatched"))
        self.assertEqual(self.run_guarded(binding, str(uuid4()), page_id=NEW)["reason"], "variant_binding_mismatch")
        self.assertEqual(self.desktop.dispatch.call_count, 2)
        self.assertEqual(self.store.bind_recipe_variant("alias", request)["status"], "not_verified")

    def replace(self, current, proof):
        return self.store.change_recipe_variant(
            APP, TASK, current["page_id"], current["recipe_id"], current["revision"], proof["request_id"])

    def test_version_replacement_rollback_and_stale_revision_are_atomic(self):
        old = self.verify(OLD, "Initial")
        change = self.verify(OLD, "New selector")
        unrelated = self.verify(NEW, "Other layout")
        a = self.store.bind_recipe_variant(TASK, old["request_id"])
        b = self.store.bind_recipe_variant(TASK, unrelated["request_id"])
        self.assertEqual(self.replace(a, unrelated)["status"], "entry_mismatch")
        self.assertEqual(self.replace(a, {"request_id": str(uuid4())})["status"], "not_verified")
        new = self.replace(a, change)
        self.assertEqual((new["status"], new["recipe_id"]), ("changed", change["recipe_id"]))
        self.assertEqual(self.select(OLD)["recipe_id"], change["recipe_id"])
        self.assertEqual(self.select(NEW)["recipe_id"], b["recipe_id"])
        self.assertEqual(self.replace(a, change)["status"], "binding_conflict")
        self.store = RecipeStore(self.store.path)
        history = self.store.read_variant_history(APP, TASK, OLD)
        first = history["changes"][0]
        self.assertEqual(first["prior_request_id"], old["request_id"])
        restored = self.replace(new, {"request_id": first["prior_request_id"]})
        self.assertEqual(restored["recipe_id"], a["recipe_id"])
        self.assertGreater(restored["revision"], new["revision"])
        self.assertEqual(self.replace(a, change)["status"], "binding_conflict")
        self.assertEqual(self.select(OLD)["recipe_id"], old["recipe_id"])
        self.assertEqual(self.store.read_variant_history(APP, TASK, OLD, limit=1)["next_offset"], 1)
        self.assertEqual(len(self.store.read_recipes()["recipes"]), 3)
        self.assertEqual(self.desktop.dispatch.call_count, 3)

    def test_replacement_race_has_one_winner_and_replay_preserves_old_receipt(self):
        initial, x, y = [self.verify(OLD, "Version " + n) for n in ("1", "2", "3")]
        entry = self.store.bind_recipe_variant(TASK, initial["request_id"])
        uid = str(uuid4())
        old = self.run_guarded(entry, uid)
        self.assertEqual(self.replace(entry, old)["status"], "not_verified")
        with ThreadPoolExecutor(2) as pool:
            choices = list(pool.map(lambda proof: self.replace(entry, proof), (x, y)))
        self.assertEqual(sum(c["status"] == "changed" for c in choices), 1)
        self.assertIn(next(c["status"] for c in choices if c["status"] != "changed"), ("binding_conflict", "busy"))
        self.assertEqual(self.run_guarded(entry, uid), {**old, "existing_request": True})
        self.assertEqual(self.run_guarded(entry, str(uuid4()))["reason"], "variant_binding_mismatch")
        self.assertEqual(self.desktop.dispatch.call_count, 4)

    def test_history_counts_once_and_exposes_no_values_or_raw_diagnostics(self):
        self.assertEqual(self.store.read_recipe_history()["summary"]["runs"], 0)
        self.assertFalse(self.store.path.exists())
        proof = self.verify(OLD, "An order")
        binding = self.store.bind_recipe_variant(TASK, proof["request_id"])
        request = str(uuid4())
        self.run_guarded(binding, request)
        self.run_guarded(binding, request)
        self.page = NEW
        self.run_guarded(binding, str(uuid4()))
        self.verify(NEW, "Another type")
        before = self.store.path.read_bytes()
        report = self.store.read_recipe_history(proof["recipe_id"], limit=2)
        self.assertEqual(before, self.store.path.read_bytes())
        self.assertEqual((report["summary"]["runs"], report["summary"]["verified"]), (3, 2))
        self.assertEqual(report["failures"], [{"reason": "page_changed", "count": 1}])
        self.assertEqual(report["next_offset"], 2)
        self.assertIsInstance(report["summary"]["average_ms"], int)
        self.assertEqual(self.store.read_recipe_history()["summary"]["runs"], 4)
        self.assertNotIn("evidence", str(report))
        self.assertNotIn(self.params["query"], str(report))

    def test_mapped_first_step_binds_only_the_proven_layout_and_checks_it_during_dispatch(self):
        self.page = NEW
        recipe = Recipe.model_validate({"app_id": APP, "name": "Open details", "steps": [
            {"op": "invoke", "target": {"role": "Button", "name": "Details"}, "method": "foreground_click",
             "page_id": OLD, "expect": {"kind": "owned_window", "page_id": DEST},
             "routes": {"dest_page_id": DEST, "source_pages": [OLD, NEW], "command_name": "Details", "order": ["toolbar"]}}
        ]})
        request = str(uuid4())
        route = Mock(kind="toolbar", page_id=NEW)
        route.dispatch.return_value = self.ticket
        with patch("desktop_core.recipes.choose_route", return_value=route):
            proof = asyncio.run(self.service.verify_recipe(request, 78, 9, recipe, {}, 0))
        self.assertEqual(proof["status"], "verified")
        bound = self.store.bind_recipe_variant(TASK, request)
        self.assertEqual(bound["page_id"], NEW)
        self.assertEqual(self.select(OLD)["status"], "no_match")
        self.assertEqual(self.select(NEW)["status"], "matched")
        self.assertTrue(self.store.route_was_verified(proof["recipe_id"], 1, NEW, "toolbar"))

        def changed_between_snapshots(*args, allowed, **kwargs):
            allowed(OLD, "toolbar")
            self.fail("a route from another layout passed the selected-layout guard")

        with patch("desktop_core.recipes.choose_route", side_effect=changed_between_snapshots):
            result = asyncio.run(self.service.run_recipe(
                str(uuid4()), 78, 9, proof["recipe_id"], {}, 0, TASK, NEW
            ))
        self.assertEqual(result["reason"], "variant_layout_changed")
        route.dispatch.assert_called_once()
