from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from desktop_core.models import Element, digest
from desktop_core.recipe_desktop import Dispatch, Review
from desktop_core.recipe_spec import Recipe
from desktop_core.recipe_store import RecipeStore
from desktop_core.recipes import Recipes


APP, SOURCE, DEST = "a" * 64, "1" * 24, "2" * 24


class BranchExecutionTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = RecipeStore(Path(temp.name) / "recipes.sqlite3")
        self.runtime = Recipes(self.store)
        self.recipe = Recipe.model_validate(
            {
                "name": "Details",
                "app_id": APP,
                "steps": [
                    {
                        "op": "invoke",
                        "page_id": SOURCE,
                        "method": "foreground_click",
                        "target": {"role": "Button", "name": "Details"},
                        "expect": {"kind": "owned_window", "page_id": DEST},
                        "routes": {
                            "source_pages": [SOURCE],
                            "dest_page_id": DEST,
                            "order": ["toolbar", "menu"],
                            "command_name": "Details",
                        },
                    }
                ],
            }
        )
        self.desktop = Mock(app_id=APP)
        self.desktop.snapshot.return_value = (None, None, SOURCE)
        self.desktop.owned.return_value = set()
        self.desktop.wait_owned.return_value = 99

        @contextmanager
        def session(_pid):
            yield self.desktop

        session_patch = patch("desktop_core.recipes.native_session", session)
        session_patch.start()
        self.addCleanup(session_patch.stop)
        self.routes = {}
        for kind in ["toolbar", "menu"]:
            route = Mock(kind=kind, page_id=SOURCE)
            receipt = Dispatch()
            receipt.done.set()
            route.dispatch.return_value = receipt
            self.routes[kind] = route

        def choose(*args, allowed, exclude):
            for kind, route in self.routes.items():
                if kind not in exclude and (allowed is None or allowed(SOURCE, kind)):
                    return route
            raise Review("route_not_verified")

        picker = patch("desktop_core.recipes.choose_route", side_effect=choose)
        picker.start()
        self.addCleanup(picker.stop)

    def execute(self, mode="verify", request=None):
        return self.runtime._run(mode, request or str(uuid4()), 7, 8, self.recipe, {}, 1000)

    def test_switch_only_while_preparation_proves_command_unsent(self):
        self.routes["toolbar"].dispatch.side_effect = Review("target_changed_before_action")
        first = self.execute()
        self.assertEqual(first["status"], "verified")
        self.assertEqual([item["kind"] for item in first["unsent_routes"]], ["toolbar"])
        book = self.store.read_recipes(recipe_id=first["recipe_id"])
        self.assertEqual(book["verified_routes"], [{"step": 1, "kind": "menu", "page_id": SOURCE}])
        self.runtime = Recipes(RecipeStore(self.store.path))
        replay = self.execute("run")
        self.assertEqual(replay["status"], "verified")
        self.assertEqual(self.routes["toolbar"].dispatch.call_count, 1)
        self.assertEqual(self.routes["menu"].dispatch.call_count, 2)

    def test_slow_unconfirmed_modal_never_selects_second_route_on_retry(self):
        self.desktop.wait_owned.side_effect = Review("owned_page_unconfirmed")
        request = str(uuid4())
        first = self.execute(request=request)
        self.assertEqual((first["status"], first["phase"]), ("needs_review", "awaiting_result"))
        self.runtime = Recipes(RecipeStore(self.store.path))
        self.assertTrue(self.execute(request=request)["existing_request"])
        self.routes["toolbar"].dispatch.assert_called_once()
        self.routes["menu"].dispatch.assert_not_called()
        self.assertEqual(self.store.read_recipes()["recipes"], [])

    def test_interrupted_before_native_return_never_switches_or_promotes(self):
        class Crash(BaseException):
            pass

        self.routes["toolbar"].dispatch.side_effect = Crash
        request = str(uuid4())
        with self.assertRaises(Crash):
            self.execute(request=request)
        receipt = self.execute(request=request)
        self.assertEqual(receipt["phase"], "dispatch_intent")
        self.assertEqual(receipt["status"], "needs_review")
        self.routes["menu"].dispatch.assert_not_called()

    def test_old_catalog_and_receipts_survive_first_write_migration(self):
        old = Recipe.model_validate(
            {
                "app_id": APP,
                "name": "Legacy",
                "steps": [
                    {
                        "op": "set_text",
                        "page_id": SOURCE,
                        "target": {"role": "Edit", "name": "Filter"},
                        "value_param": "text",
                    }
                ],
            }
        )
        definition = old.model_dump(exclude_none=True)
        token = str(uuid4())
        key = digest(definition)
        db = sqlite3.connect(self.store.path)
        try:
            db.executescript("""CREATE TABLE settings (intent_salt BLOB NOT NULL);
                INSERT INTO settings VALUES (randomblob(32));
                CREATE TABLE recipes (id TEXT PRIMARY KEY, app_id TEXT, name TEXT, steps INTEGER, definition TEXT);
                CREATE TABLE runs (request_id TEXT PRIMARY KEY,intent TEXT,receipt TEXT);
                PRAGMA user_version=1;""")
            db.execute(
                "INSERT INTO recipes VALUES (?,?,?,?,?)", (key, APP, "Legacy", 1, json.dumps(definition))
            )
            db.execute("INSERT INTO runs VALUES (?,?,?)", (token, "fixture", '{"status":"verified"}'))
            db.commit()
            self.assertEqual(self.store.read_recipes(recipe_id=key)["verified_routes"], [])
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 1)
            self.execute()
            self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 2)
            self.assertEqual(self.store.load(key), old)
            self.assertEqual(self.store.read_recipes(request_id=token)["status"], "verified")
        finally:
            db.close()

    def test_missing_overwrite_confirmation_never_promotes_from_the_save_click(self):
        path = self.store.path.parent / "sample.txt"
        path.write_text("previous")
        recipe = Recipe.model_validate(
            {
                "name": "Save",
                "app_id": APP,
                "steps": [
                    {
                        "op": "set_text",
                        "page_id": SOURCE,
                        "provider": "win32",
                        "target": {"role": "Edit", "automation_id": "1148"},
                        "value_param": "dest",
                    },
                    {
                        "op": "invoke",
                        "page_id": SOURCE,
                        "provider": "win32",
                        "target": {"role": "Button", "automation_id": "1"},
                        "expect": {
                            "kind": "file_sha256",
                            "path_param": "dest",
                            "sha256_param": "hash",
                            "collision": {
                                "confirmation_page_id": DEST,
                                "policy_param": "on_exists",
                                "confirm_target": {"role": "Button", "automation_id": "6"},
                            },
                        },
                    },
                ],
            }
        )
        field = Element(
            "field", "Edit", str(path), (0, 0, 10, 10), "win32", locator={"automation_id": "1148"}
        )
        save = Element("save", "Button", "Save", (0, 0, 10, 10), "win32", locator={"automation_id": "1"})
        observation = Mock(elements=[field, save], metadata={"window_class": "#32770"})
        self.desktop.target.side_effect = [
            (1, observation, field),
            (1, observation, field),
            (1, observation, save),
        ]
        completed = Dispatch()
        completed.done.set()
        self.desktop.dispatch.return_value = completed
        token = str(uuid4())
        params = {"dest": str(path), "hash": sha256(b"new").hexdigest(), "on_exists": "overwrite"}
        with patch(
            "desktop_core.recipe_collision.resolve_collision",
            side_effect=Review("overwrite_prompt_unconfirmed"),
        ):
            receipt = self.runtime._run("verify", token, 7, 8, recipe, params, 100)
        self.assertFalse(receipt["last_dispatch_returned"])
        self.assertTrue(receipt["can_recheck_file"])
        path.write_bytes(b"new")  # Independent external writer, still no proven confirmation.
        repeated = Recipes(self.store)._run("verify", token, 7, 8, recipe, params, 100)
        self.assertEqual(repeated["status"], "result_observed")
        self.assertEqual(self.desktop.dispatch.call_count, 2)
        self.assertEqual(self.store.read_recipes()["recipes"], [])
