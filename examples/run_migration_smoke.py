"""Upgrade a real previous executable's synthetic task database, then switch back to the original rule."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from uuid import uuid4

if __package__:
    from .run_maintenance_smoke import rule, switch, trial
    from .run_query_smoke import PARAMS, TASK, compile_wpf
    from .run_upgrade_smoke import app, context, events, require, service
else:
    from run_maintenance_smoke import rule, switch, trial
    from run_query_smoke import PARAMS, TASK, compile_wpf
    from run_upgrade_smoke import app, context, events, require, service


def version(profile):
    (database,) = profile.rglob("recipes.sqlite3")
    db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        require(db.execute("PRAGMA quick_check").fetchone()[0] == "ok", "damaged database")
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


def exercise(previous, exe, root):
    profile, fixture = root / "profile", root / "Orders.exe"
    compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
    proof, old_request = str(uuid4()), str(uuid4())
    with service(previous, profile) as old:
        with app(fixture, root / "preview", "preview-one") as w:
            detail = context(old, w)["page_id"]
        with app(fixture, root / "before", "one") as w:
            home = context(old, w)
            draft = rule(home["app_id"], home["page_id"], detail)
            draft.pop("source")
            draft["steps"].pop()
            first = old.tool("verify_recipe", **w, recipe=draft, request_id=proof, parameters=PARAMS, timeout_ms=5000)
            require(first["status"] == "verified", "old executable could not verify", first)
            bound = old.tool("bind_recipe_variant", task_key=TASK, verification_request_id=proof)
            require(bound["status"] == "bound", "could not create a previous binding", bound)
        scope = dict(task_key=TASK, app_id=home["app_id"], page_id=home["page_id"])
        original = dict(recipe_id=first["recipe_id"], variant_task_key=TASK, variant_page_id=home["page_id"],
                        parameters=PARAMS, timeout_ms=5000)
        with app(fixture, root / "before-run", "one") as w:
            before = old.tool("run_recipe", **w, request_id=old_request, **original)
            require(before["status"] == "verified" and events(root / "before-run") == Counter(query=1),
                    "original replay failed", before)

    def repeat(client, tag):
        with app(fixture, root / tag, "one") as window:
            result = client.tool("run_recipe", **window, request_id=old_request, **original)
            require(result.get("existing_request") and result["status"] == "verified" and not events(root / tag),
                    "old request replayed or lost", result)
            conflict = client.tool("run_recipe", **window, request_id=old_request,
                                   **{**original, "parameters": {**PARAMS, "query": "other"}})
            require(conflict["status"] == "request_conflict" and not events(root / tag),
                    "old request accepted changed arguments", conflict)

    schemas = [version(profile)]
    with service(exe, profile, readonly=True) as reader:
        current = reader.tool("read_variant_history", **scope)["current"]
        require(current["revision"] == 0 and current["recipe_id"] == first["recipe_id"],
                "missing original", current)
        require(reader.tool("read_recipes", request_id=old_request)["status"] == "verified", "lost receipt")
    schemas.append(version(profile))
    with service(exe, profile) as client:
        repeat(client, "same-before")
        with app(fixture, root / "after", "one") as w:
            repair = rule(home["app_id"], home["page_id"], detail, repair=True)
            proof_b = str(uuid4())
            verified = client.tool("verify_recipe", **w, recipe=repair, request_id=proof_b,
                                   parameters=PARAMS, timeout_ms=5000)
            require(verified["status"] == "verified", "new verification failed", verified)
        changed = switch(client, current, proof_b)
        require(changed["status"] == "changed", "could not switch", changed)
        trial(client, fixture, root / "new", changed)
        repeat(client, "same-after")
    schemas.append(version(profile))
    with service(exe, profile) as client:
        history = client.tool("read_variant_history", **scope)
        require(history["changes"][0]["prior_request_id"] == proof, "original proof missing")
        restored = switch(client, history["current"], proof)
        require(restored["recipe_id"] == first["recipe_id"] and restored["status"] == "changed",
                "rollback failed", restored)
    with service(exe, profile) as client:
        repeat(client, "same-restored")
        with app(fixture, root / "restored", "one") as w:
            selection = client.tool("select_recipe_variant", **w, task_key=TASK)
            require(selection.get("recipe_id") == first["recipe_id"], "wrong rule after restart", selection)
            after = client.tool("run_recipe", **w, request_id=str(uuid4()), **original)
            require(after["status"] == "verified" and events(root / "restored") == Counter(query=1),
                    "restored replay failed", after)
    schemas.append(version(profile))
    require(schemas == [3, 3, 4, 4], "unexpected schema transitions", schemas)
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "previous_sha256": sha256(previous.read_bytes()).hexdigest(),
            "schema_on_open_after_read_after_change_after_rollback": schemas,
            "prior_receipt_recoveries": 3, "changed_arguments_rejected": 3, "repeat_actions": 0,
            "original_rule_after_restart": after["status"], "new_rule_replay": "verified"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Migration-") as tmp:
        report = exercise(args.previous.resolve(strict=True), args.exe.resolve(strict=True), Path(tmp))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
