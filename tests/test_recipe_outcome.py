import asyncio
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.recipe_desktop import Dispatch
from desktop_core.recipe_outcome import with_next_action
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


class RecipeOutcomeTests(unittest.TestCase):
    def test_next_action_uses_status_reason_and_prior_progress(self):
        first = {"phase": "not_dispatched", "steps_verified": 0}
        recheck = {"operation": "run", "request_id": str(uuid4()), "can_recheck_file": True}
        cases = (
            ({"status": "verified"}, "done"),
            ({"status": "already_satisfied"}, "done"),
            ({"status": "running", "phase": "dispatch_intent"}, "read_status"),
            ({"status": "needs_review", "reason": "file_exists_stop"}, "stop"),
            (
                {"status": "needs_review", "reason": "file_exists_policy_required", **first},
                "request_user_policy",
            ),
            ({"status": "needs_review", "reason": "route_not_verified", **first}, "review_recipe"),
            (
                {"status": "needs_review", "reason": "route_not_verified", **first, "steps_verified": 1},
                "review_evidence",
            ),
            (
                {
                    "status": "needs_review",
                    "reason": "file_exists_policy_required",
                    "phase": "awaiting_result",
                },
                "review_evidence",
            ),
            (
                {"status": "needs_review", "reason": "file_result_unconfirmed", **recheck},
                "recheck_file_same_request",
            ),
            ({"status": "needs_review", "reason": "file_result_unconfirmed"}, "review_evidence"),
            ({"status": "needs_review", "reason": "dispatch_outcome_unknown", **recheck}, "review_evidence"),
            ({"status": "result_observed", "reason": "dispatch_not_confirmed"}, "review_evidence"),
            ({"status": "request_conflict"}, "review_evidence"),
            ({"status": "unknown_future_status", **recheck}, "review_evidence"),
        )
        for receipt, expected in cases:
            with self.subTest(receipt=receipt):
                self.assertEqual(with_next_action(receipt), {**receipt, "next_action": expected})
                self.assertNotIn("next_action", receipt)

    def test_old_receipts_work_without_migrating_or_writing(self):
        with TemporaryDirectory() as folder:
            store = RecipeStore(Path(folder) / "recipes.sqlite3")
            request = str(uuid4())
            with sqlite3.connect(store.path) as db:
                db.execute("CREATE TABLE runs (request_id TEXT PRIMARY KEY, receipt TEXT NOT NULL)")
                db.execute("INSERT INTO runs VALUES (?, ?)", (request, '{"status":"running"}'))
                db.execute("PRAGMA user_version=1")
            db.close()
            before = store.path.read_bytes()
            self.assertEqual(
                store.read_recipes(request_id=request), {"status": "running", "next_action": "read_status"}
            )
            self.assertEqual(store.path.read_bytes(), before)

    def test_action_and_read_only_endpoints_report_same_advice_without_replaying(self):
        with TemporaryDirectory() as folder:
            store = RecipeStore(Path(folder) / "recipes.sqlite3")
            service = Recipes(store)
            req = str(uuid4())
            app, page = "a" * 64, "1" * 24
            recipe = Recipe.model_validate(
                {
                    "name": "Save",
                    "app_id": app,
                    "steps": [
                        {
                            "op": "invoke",
                            "page_id": page,
                            "target": {"role": "Button", "name": "Save"},
                            "expect": {"kind": "file_sha256", "path_param": "path", "sha256_param": "hash"},
                        }
                    ],
                }
            )
            output = Path(folder) / "sample"
            params = {"path": str(output), "hash": sha256(b"proof").hexdigest()}

            def verify():
                return asyncio.run(service.verify_recipe(req, 1, 2, recipe, params, 0))

            self.assertEqual(store.read_recipes(request_id=req)["next_action"], "review_evidence")
            self.assertEqual(
                asyncio.run(service.run_recipe(req, 1, 2, "b" * 64, params, 0))["next_action"],
                "review_recipe",
            )
            with patch("desktop_core.recipes.application_lock", return_value=nullcontext(False)):
                self.assertEqual(verify()["next_action"], "retry_same_request")
            self.assertFalse(store.path.exists())

            desktop = Mock(app_id=app)
            desktop.snapshot.return_value = (None, None, page)
            desktop.target.return_value = (None, None, None)
            ticket = Dispatch()
            ticket.done.set()
            desktop.dispatch.return_value = ticket
            with patch("desktop_core.recipes.native_session", return_value=nullcontext(desktop)):
                first = verify()
                self.assertEqual(first["next_action"], "recheck_file_same_request")
                output.write_bytes(b"proof")
                with patch.object(Recipes, "_file", side_effect=AssertionError("status checked output")):
                    self.assertEqual(store.read_recipes(request_id=req), first)
                final = verify()
                self.assertEqual(final["next_action"], "done")
                self.assertTrue(final["reconciled"])
                self.assertEqual(store.read_recipes(request_id=req)["next_action"], "done")
                replay = asyncio.run(service.run_recipe(str(uuid4()), 1, 2, final["recipe_id"], params, 0))
                self.assertEqual((replay["status"], replay["next_action"]), ("already_satisfied", "done"))
                conflict = asyncio.run(service.run_recipe(req, 1, 2, final["recipe_id"], params, 0))
                self.assertEqual(
                    (conflict["status"], conflict["next_action"]), ("request_conflict", "review_evidence")
                )
            desktop.dispatch.assert_called_once()
            self.assertNotIn("next_action", store.read_recipes())
            self.assertNotIn("next_action", store.read_recipes(recipe_id=final["recipe_id"]))
            with store.connection() as db:
                self.assertTrue(
                    all("next_action" not in row[0] for row in db.execute("SELECT receipt FROM runs"))
                )
