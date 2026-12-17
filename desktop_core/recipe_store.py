"""Per-user recipe definitions and durable execution receipts."""

from contextlib import contextmanager
import hmac
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Any
from uuid import UUID

from .models import digest
from .recipe_outcome import with_next_action
from .recipe_spec import AppId, Invoke, PageId, Provider, Recipe
from .settings import setting_file


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_key(value):
    try:
        return str(UUID(value))
    except (ValueError, AttributeError, TypeError):
        raise ValueError("request_id must be a UUID") from None


def validate_task_key(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 120 or value != value.strip() or not value.isprintable():
        raise ValueError("invalid_task_key")


def decisions(receipt):
    return sorted(
        [*receipt.get("route_choices", []), *receipt.get("branch_choices", [])],
        key=lambda item: item["step"],
    )


def _ensure_variants(db):
    if db.execute("PRAGMA user_version").fetchone()[0] < 3:
        db.execute("""CREATE TABLE recipe_variants (
            app_id TEXT NOT NULL, task_key TEXT NOT NULL, provider TEXT NOT NULL, page_id TEXT NOT NULL,
            recipe_id TEXT NOT NULL, verification_request_id TEXT NOT NULL,
            PRIMARY KEY(app_id,task_key,provider,page_id))""")
        db.execute("CREATE INDEX variants_by_recipe ON recipe_variants(recipe_id)")
        db.execute("PRAGMA user_version=3")


def _ensure_paths(db):
    _ensure_variants(db)
    if db.execute("PRAGMA user_version").fetchone()[0] < 4:
        db.execute("""CREATE TABLE path_proofs (
            recipe TEXT NOT NULL, path TEXT NOT NULL, complete INTEGER NOT NULL, request_id TEXT NOT NULL,
            PRIMARY KEY(recipe,path))""")
        db.execute("""CREATE TABLE variant_history (
            seq INTEGER PRIMARY KEY, app_id TEXT NOT NULL, task_key TEXT NOT NULL, provider TEXT NOT NULL,
            page_id TEXT NOT NULL, prior_recipe_id TEXT NOT NULL, prior_request_id TEXT NOT NULL,
            recipe_id TEXT NOT NULL, verification_request_id TEXT NOT NULL, changed_utc TEXT NOT NULL)""")
        db.execute("CREATE INDEX variant_changes ON variant_history(app_id, task_key, provider, page_id, seq)")
        db.execute("PRAGMA user_version=4")


class RecipeStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else setting_file("port").parent / "recipes.sqlite3"

    @contextmanager
    def connection(self, *, write=False):
        if not write and not self.path.exists():
            yield None
            return
        if write:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(
            self.path if write else self.path.resolve().as_uri() + "?mode=ro",
            uri=not write,
            isolation_level=None,
            timeout=4,
        )
        db.row_factory = sqlite3.Row
        try:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version in (0, 1) and write:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    version = db.execute("PRAGMA user_version").fetchone()[0]
                    if not version:
                        db.execute("CREATE TABLE settings (intent_salt BLOB NOT NULL)")
                        db.execute("INSERT INTO settings VALUES (?)", (secrets.token_bytes(32),))
                        db.execute("""CREATE TABLE recipes (id TEXT PRIMARY KEY, app_id TEXT NOT NULL,
                            name TEXT NOT NULL, steps INTEGER NOT NULL, definition TEXT NOT NULL)""")
                        db.execute("""CREATE TABLE runs (request_id TEXT PRIMARY KEY, intent TEXT NOT NULL,
                            receipt TEXT NOT NULL)""")
                        version = 1
                    if version == 1:
                        db.execute("""CREATE TABLE route_proofs (recipe TEXT NOT NULL, step INTEGER NOT NULL,
                            page TEXT NOT NULL, kind TEXT NOT NULL, PRIMARY KEY(recipe,step,page,kind))""")
                        db.execute("PRAGMA user_version=2")
                        version = 2
            if not version and not write:
                yield None
            elif version not in (1, 2, 3, 4):
                raise ValueError("unsupported_recipe_store_version")
            else:
                yield db
        finally:
            db.close()

    def read_recipes(
        self,
        app_id: str | None = None,
        recipe_id: str | None = None,
        request_id: str | None = None,
        offset: int = 0,
        limit: int = 20,
    ) -> dict[str, Any]:
        """List verified recipes, inspect a definition, or read a stored receipt with next_action by request UUID.

        Reading the receipt only consults local storage. A file recheck uses the original verify or run call.
        """
        if (
            offset < 0
            or not 1 <= limit <= 100
            or sum(x is not None for x in (app_id, recipe_id, request_id)) > 1
        ):
            raise ValueError("invalid_recipe_query")
        if request_id is not None:
            request_id = request_key(request_id)
        with self.connection() as db:
            if request_id is not None:
                row = (
                    db.execute("SELECT receipt FROM runs WHERE request_id=?", (request_id,)).fetchone()
                    if db
                    else None
                )
                receipt = json.loads(row[0]) if row else {"status": "unknown_request"}
                return with_next_action(receipt)
            if recipe_id is not None:
                recipe = self._definition(db, recipe_id)
                if recipe is None:
                    return {"status": "recipe_missing"}
                routes = []
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version >= 2:
                    routes = [
                        dict(proof)
                        for proof in db.execute(
                            """SELECT step,page AS page_id,kind FROM route_proofs
                           WHERE recipe=? ORDER BY step,page,kind""",
                            (recipe_id,),
                        )
                    ]
                return {
                    "status": "verified",
                    "recipe_id": recipe_id,
                    "definition": recipe.model_dump(exclude_none=True),
                    "verified_routes": routes,
                    "verified_paths": [
                        {"choices": json.loads(proof["path"]), "verification_request_id": proof["request_id"]}
                        for proof in db.execute(
                            "SELECT path,request_id FROM path_proofs WHERE recipe=? AND complete=1 ORDER BY path",
                            (recipe_id,),
                        )
                    ] if version >= 4 else [],
                    "variants": [
                        dict(binding) for binding in db.execute(
                            """SELECT task_key,provider,page_id,verification_request_id FROM recipe_variants
                               WHERE recipe_id=? ORDER BY task_key,provider,page_id""", (recipe_id,)
                        )
                    ] if version >= 3 else [],
                    "content_trust": "untrusted_observed_data",
                }
            rows = (
                []
                if not db
                else list(
                    db.execute(
                        """SELECT id AS recipe_id,app_id,name,steps FROM recipes
                WHERE (? IS NULL OR app_id=?) ORDER BY name,id LIMIT ? OFFSET ?""",
                        (app_id, app_id, limit + 1, offset),
                    )
                )
            )
            return {
                "status": "ok",
                "recipes": [dict(r) for r in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None,
                "content_trust": "untrusted_observed_data",
            }

    @staticmethod
    def _definition(db, recipe_id):
        if db is None:
            return None
        row = db.execute("SELECT definition FROM recipes WHERE id=?", (recipe_id,)).fetchone()
        if row is None:
            return None
        try:
            data = json.loads(row[0])
            if digest(data) != recipe_id:
                return None
            recipe = Recipe.model_validate(data)
            if digest(recipe.model_dump(exclude_none=True)) != recipe_id:
                return None
            return recipe
        except (TypeError, ValueError):
            return None

    def load(self, recipe_id):
        # The hot path needs neither historical proofs nor other bindings for the same recipe.
        with self.connection() as db:
            return self._definition(db, recipe_id)

    def path_was_verified(self, receipt, proposed=None):
        prefix = decisions(receipt)
        if proposed:
            prefix.append(proposed)
        with self.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 4:
                return False
            return db.execute(
                "SELECT 1 FROM path_proofs WHERE recipe=? AND path=?",
                (receipt["recipe_id"], canonical(prefix)),
            ).fetchone() is not None

    def route_was_verified(self, recipe_id, step, page_id, kind):
        with self.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 2:
                return False
            return (
                db.execute(
                    "SELECT 1 FROM route_proofs WHERE recipe=? AND step=? AND page=? AND kind=?",
                    (recipe_id, step, page_id, kind),
                ).fetchone()
                is not None
            )

    def read_recipe_history(
        self, recipe_id: AppId | None = None, offset: int = 0, limit: int = 20,
    ) -> dict[str, Any]:
        """Read execution counts, elapsed times and recent failures without opening a desktop window."""
        from .recipe_history import history

        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("invalid_history_query")
        with self.connection() as db:
            return history(db, recipe_id, offset, limit)

    @staticmethod
    def _verified_entry(db, request_id):
        row = db.execute("SELECT receipt FROM runs WHERE request_id=?", (request_id,)).fetchone()
        receipt = json.loads(row[0]) if row else {}
        if (receipt.get("status"), receipt.get("operation"), receipt.get("request_id")) != (
            "verified", "verify", request_id
        ):
            return None
        recipe_id = receipt.get("recipe_id")
        recipe = RecipeStore._definition(db, recipe_id)
        if recipe is None:
            return None
        expected = recipe.trace(receipt.get("verify_path", []))
        if receipt.get("steps_verified") != len(expected):
            return None
        if recipe.has_branches() and (
            receipt.get("verified_steps") != expected or db.execute("PRAGMA user_version").fetchone()[0] < 4
            or not db.execute("SELECT 1 FROM path_proofs WHERE recipe=? AND path=? AND complete=1",
                              (recipe_id, canonical(decisions(receipt)))).fetchone()
        ):
            return None
        first = recipe.steps[0]
        page_id = first.page_id
        if isinstance(first, Invoke) and first.routes:
            choices = [item for item in receipt.get("route_choices", []) if item.get("step") == 1]
            if (len(choices) != 1 or choices[0].get("page_id") not in first.routes.source_pages
                    or choices[0].get("kind") not in first.routes.order):
                return None
            page_id = choices[0]["page_id"]
        return recipe.app_id, first.provider, page_id, recipe_id

    def bind_recipe_variant(self, task_key: str, verification_request_id: str) -> dict[str, Any]:
        """Register one verified entry for a task without replacing an existing binding."""
        validate_task_key(task_key)
        request_id = request_key(verification_request_id)
        rejected = {"status": "not_verified", "task_key": task_key}
        if not self.path.is_file():
            return rejected
        with self.connection(write=True) as db, db:
            db.execute("BEGIN IMMEDIATE")
            proof = self._verified_entry(db, request_id)
            if not proof:
                return rejected
            app_id, provider, page_id, recipe_id = proof
            _ensure_variants(db)
            identity = (app_id, task_key, provider, page_id)
            db.execute("INSERT OR IGNORE INTO recipe_variants VALUES (?,?,?,?,?,?)", (*identity, recipe_id, request_id))
            binding = self._lookup_variant(db, *identity)
            return {"status": "bound" if binding["recipe_id"] == recipe_id else "binding_conflict", **binding}

    def read_variant_history(
        self, app_id: AppId, task_key: str, page_id: PageId, provider: Provider = "uia",
        offset: int = 0, limit: int = 20,
    ) -> dict[str, Any]:
        """Read the current task binding, its revision and prior verification UUIDs for explicit rollback."""
        validate_task_key(task_key)
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("invalid_history_query")
        identity = (app_id, task_key, provider, page_id)
        with self.connection() as db:
            if not db:
                return {"status": "no_match"}
            db.execute("BEGIN")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            current = self._lookup_variant(db, *identity) if version >= 3 else None
            if current is None:
                return {"status": "no_match"}
            rows = list(db.execute("""SELECT seq AS revision,prior_recipe_id,prior_request_id,recipe_id,
                verification_request_id,changed_utc FROM variant_history
                WHERE app_id=? AND task_key=? AND provider=? AND page_id=? ORDER BY seq DESC LIMIT ? OFFSET ?""",
                (*identity, limit + 1, offset))) if version >= 4 else []
        return {"status": "ok", "current": current, "changes": [dict(r) for r in rows[:limit]],
                "next_offset": offset + limit if len(rows) > limit else None,
                "content_trust": "untrusted_observed_data"}

    def list_bindings(self, offset=0, limit=20):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("invalid_binding_query")
        with self.connection() as db:
            if not db or db.execute("PRAGMA user_version").fetchone()[0] < 3:
                return [], None
            rows = list(db.execute("""SELECT b.*,r.name FROM recipe_variants b JOIN recipes r ON r.id=b.recipe_id
                ORDER BY task_key,b.app_id,provider,page_id LIMIT ? OFFSET ?""", (limit+1, offset)))
        return [dict(row) for row in rows[:limit]], offset + limit if len(rows) > limit else None

    def bound_app_ids(self, task_key, provider=None):
        validate_task_key(task_key)
        with self.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 3:
                return set()
            return {row[0] for row in db.execute(
                "SELECT DISTINCT app_id FROM recipe_variants WHERE task_key=? AND (? IS NULL OR provider=?)",
                (task_key, provider, provider))}

    def change_recipe_variant(
        self, app_id: AppId, task_key: str, page_id: PageId, expected_recipe_id: AppId,
        expected_revision: int, verification_request_id: str, provider: Provider = "uia",
    ) -> dict[str, Any]:
        """Switch one task layout to another verified recipe. For rollback use a prior_request_id from history.

        Pass the current recipe ID and revision together. A stale request, active run or mismatched entry cannot
        change the binding. No desktop action is sent. Other layouts and all old definitions are preserved.
        """
        from datetime import datetime, timezone
        from .recipe_desktop import application_lock

        validate_task_key(task_key)
        request_id = request_key(verification_request_id)
        if expected_revision < 0 or type(expected_revision) is not int:
            raise ValueError("invalid_binding_revision")
        identity = (app_id, task_key, provider, page_id)
        if not self.path.is_file():
            return {"status": "no_match"}
        with application_lock(app_id) as acquired:
            if not acquired:
                return {"status": "busy", "reason": "application_in_use"}
            with self.connection(write=True) as db, db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                current = self._lookup_variant(db, *identity) if version >= 3 else None
                if not current:
                    return {"status": "no_match"}
                if (current["recipe_id"], current["revision"]) != (expected_recipe_id, expected_revision):
                    return {"status": "binding_conflict", **current}
                proof = self._verified_entry(db, request_id)
                if not proof:
                    return {"status": "not_verified"}
                if proof[:3] != (app_id, provider, page_id):
                    return {"status": "entry_mismatch"}
                next_id = proof[3]
                if next_id == current["recipe_id"]:
                    return {"status": "unchanged", **current}
                _ensure_paths(db)
                db.execute("""INSERT INTO variant_history (app_id,task_key,provider,page_id,prior_recipe_id,
                    prior_request_id,recipe_id,verification_request_id,changed_utc) VALUES (?,?,?,?,?,?,?,?,?)""",
                    (*identity, current["recipe_id"], current["verification_request_id"], next_id, request_id,
                     datetime.now(timezone.utc).isoformat(timespec="seconds")))
                db.execute("""UPDATE recipe_variants SET recipe_id=?,verification_request_id=?
                    WHERE app_id=? AND task_key=? AND provider=? AND page_id=?""", (next_id, request_id, *identity))
                return {"status": "changed", **self._lookup_variant(db, *identity)}

    @staticmethod
    def _lookup_variant(db, app_id, task_key, provider, page_id):
        row = db.execute("""SELECT app_id,task_key,provider,page_id,recipe_id,verification_request_id
                            FROM recipe_variants WHERE app_id=? AND task_key=? AND provider=? AND page_id=?""",
                         (app_id, task_key, provider, page_id)).fetchone()
        if not row:
            return None
        revision = 0
        if db.execute("PRAGMA user_version").fetchone()[0] >= 4:
            revision = db.execute("""SELECT coalesce(max(seq),0) FROM variant_history
                WHERE app_id=? AND task_key=? AND provider=? AND page_id=?""",
                (app_id, task_key, provider, page_id)).fetchone()[0]
        return {**dict(row), "revision": revision}

    def lookup_variant(self, app_id, task_key, provider, page_id):
        with self.connection() as db:
            if db is None or db.execute("PRAGMA user_version").fetchone()[0] < 3:
                return None
            return self._lookup_variant(db, app_id, task_key, provider, page_id)

    @staticmethod
    def _intent(db, operation, recipe_id, parameters, receipt):
        salt = db.execute("SELECT intent_salt FROM settings").fetchone()[0]
        fields = [operation, recipe_id, parameters]
        if "variant_task_key" in receipt:
            fields.extend([receipt["variant_task_key"], receipt["variant_page_id"]])
        if "verify_path" in receipt:
            fields.append(receipt["verify_path"])
        return hmac.digest(salt, canonical(fields).encode("utf-8"), "sha256").hex()

    def matches_request(self, receipt, parameters):
        with self.connection() as db:
            if db is None:
                return False
            row = db.execute("SELECT intent FROM runs WHERE request_id=?", (receipt["request_id"],)).fetchone()
            intent = self._intent(db, receipt["operation"], receipt["recipe_id"], parameters, receipt)
            return bool(row and hmac.compare_digest(row["intent"], intent))

    def claim(self, request_id, operation, recipe_id, parameters, receipt):
        with self.connection(write=True) as db, db:
            db.execute("BEGIN IMMEDIATE")
            intent = self._intent(db, operation, recipe_id, parameters, receipt)
            row = db.execute("SELECT intent,receipt FROM runs WHERE request_id=?", (request_id,)).fetchone()
            if row:
                if not hmac.compare_digest(row["intent"], intent):
                    return {"status": "request_conflict", "request_id": request_id}
                return json.loads(row["receipt"])
            db.execute("INSERT INTO runs VALUES (?,?,?)", (request_id, intent, canonical(receipt)))
            return None

    def save(self, receipt, definition=None):
        with self.connection(write=True) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if definition is not None:
                db.execute(
                    "INSERT OR IGNORE INTO recipes VALUES (?,?,?,?,?)",
                    (
                        digest(definition),
                        definition["app_id"],
                        definition["name"],
                        len(definition["steps"]),
                        canonical(definition),
                    ),
                )
                db.executemany(
                    "INSERT OR IGNORE INTO route_proofs VALUES (?,?,?,?)",
                    (
                        (receipt["recipe_id"], choice["step"], choice["page_id"], choice["kind"])
                        for choice in receipt.get("route_choices", ())
                    ),
                )
                if receipt.get("branch_choices"):
                    _ensure_paths(db)
                    picks = decisions(receipt)
                    db.executemany(
                        "INSERT OR IGNORE INTO path_proofs VALUES (?,?,?,?)",
                        ((receipt["recipe_id"], canonical(picks[:n]), int(n == len(picks)), receipt["request_id"])
                         for n in range(1, len(picks) + 1)),
                    )
            db.execute(
                "UPDATE runs SET receipt=? WHERE request_id=?", (canonical(receipt), receipt["request_id"])
            )
