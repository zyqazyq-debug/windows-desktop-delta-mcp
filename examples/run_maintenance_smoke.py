"""Prove guarded switching, rollback and recovery on a synthetic WPF app, without physical input."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

if __package__:
    from .run_query_smoke import PARAMS, TASK, compile_wpf, output_plan, target
    from .run_upgrade_smoke import app, context, events, require, service
else:
    from run_query_smoke import PARAMS, TASK, compile_wpf, output_plan, target
    from run_upgrade_smoke import app, context, events, require, service


def rule(app_id, home, detail, *, repair=False):
    return {"name": "Order lookup " + ("B" if repair else "A"), "app_id": app_id,
            "source": "repair" if repair else "manual", "steps": [
        {"op": "set_text", "target": target("filter"), "value_param": "query", "page_id": home},
        {"op": "invoke", "target": target("query", "Button") if repair else {"role": "Button", "name": "Search"},
         "page_id": home, "expect": {"kind": "control_value", "page_id": detail,
                                     "target": target("record"), "value_param": "number"}},
        {"op": "read_fields", "page_id": detail, "plan": output_plan()},
    ]}


def switch(client, binding, proof):
    return client.tool("change_recipe_variant", task_key=TASK, app_id=binding["app_id"], page_id=binding["page_id"],
                       expected_recipe_id=binding["recipe_id"], expected_revision=binding["revision"],
                       verification_request_id=proof)


def trial(client, fixture, folder, selected, *, stale=None):
    with app(fixture, folder, "one") as w:
        match = client.tool("select_recipe_variant", **w, task_key=TASK)
        require(match.get("recipe_id") == selected["recipe_id"], "wrong active rule", match)
        args = dict(**w, parameters=PARAMS, timeout_ms=5000, variant_task_key=TASK, variant_page_id=match["page_id"])
        if stale:
            blocked = client.tool("run_recipe", request_id=str(uuid4()), recipe_id=stale["recipe_id"], **args)
            require(blocked.get("reason") == "variant_binding_mismatch" and not events(folder),
                    "stale selection performed input", blocked)
        uid = str(uuid4())
        run = client.tool("run_recipe", request_id=uid, recipe_id=selected["recipe_id"], **args)
        require(run.get("output", {}).get("fields", {}).get("record") == PARAMS["number"], "wrong order", run)
        require(events(folder) == Counter(query=1), "duplicate query")
        return uid


def exercise(exe, root, fixture, profile):
    proofs = []
    with service(exe, profile) as client:
        with app(fixture, root / "preview", "preview-one") as w:
            detail = context(client, w)["page_id"]
        for tag in ("A", "B"):
            folder = root / tag
            with app(fixture, folder, "one") as w:
                home = context(client, w)
                draft = rule(home["app_id"], home["page_id"], detail, repair=tag == "B")
                uid = str(uuid4())
                result = client.tool("verify_recipe", **w, parameters=PARAMS, timeout_ms=6000, recipe=draft, request_id=uid)
                require(result.get("status") == "verified", "verification failed", result)
                proofs.append(uid)
                current = client.tool("bind_recipe_variant", task_key=TASK, verification_request_id=uid)
                require(current["status"] == ("bound" if tag == "A" else "binding_conflict"),
                        "insert-only binding replaced a rule", current)
                require(events(folder) == Counter(query=1), "unexpected duplicate")
        initial = current
        next_rule = switch(client, initial, proofs[1])
        require(next_rule["status"] == "changed" and next_rule["revision"] > 0, "switch failed", next_rule)
        require(switch(client, initial, proofs[1])["status"] == "binding_conflict", "stale write accepted")
        run = trial(client, fixture, root / "version-b", next_rule, stale=initial)
    scope = dict(app_id=home["app_id"], task_key=TASK, page_id=home["page_id"])
    with service(exe, profile, readonly=True) as reader:
        tools = {t["name"] for t in reader.request("tools/list", {})["tools"]}
        require({"read_variant_history", "read_recipe_history", "read_recipe_output"} <= tools
                and not {"change_recipe_variant", "bind_recipe_variant", "verify_recipe", "run_recipe"} & tools,
                "read-only tool list mismatch")
        history = reader.tool("read_variant_history", **scope)
        require(history["changes"][0]["prior_request_id"] == proofs[0], "prior version lost", history)
        with app(fixture, root / "stale-order", "preview-stale") as w:
            read = reader.tool("read_recipe_output", **w, parameters=PARAMS, timeout_ms=750, request_id=run)
            require(read.get("reason") == "field_identity_mismatch" and "output" not in read,
                    "another record returned", read)
            require(not events(root / "stale-order"), "recovery issued an action")
    with service(exe, profile) as client:
        restored = switch(client, history["current"], history["changes"][0]["prior_request_id"])
        require(restored["status"] == "changed" and restored["recipe_id"] == initial["recipe_id"],
                "wrong restored rule", restored)
        require(switch(client, initial, proofs[1])["status"] == "binding_conflict", "stale revision accepted")
        trial(client, fixture, root / "version-a", restored)
        history = client.tool("read_variant_history", **scope)
        require(len(history["changes"]) == 2, "lineage incomplete", history)
        stats = client.tool("read_recipe_history")
        require(stats["summary"]["verified"] == 4 and stats["summary"]["needs_review"] == 1
                and stats["failures"] == [{"reason": "variant_binding_mismatch", "count": 1}],
                "summary does not agree with fixture events", stats)
        require(all(secret not in str(stats) for secret in PARAMS.values()), "runtime values in history")
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "fixture": "WPF", "active_sequence": ["A", "B", "A"],
            "revisions": [initial["revision"], next_rule["revision"], restored["revision"]],
            "stale_writes_rejected": 2, "stale_run_actions": 0, "other_record": read["reason"],
            "read_only_allowlist": True, "history": stats["summary"], "replayed_queries": 2}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-History-") as tmp:
        root = Path(tmp)
        fixture = root / "History.exe"
        compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
        report = exercise(args.exe.resolve(strict=True), root, fixture, root / "profile")
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
