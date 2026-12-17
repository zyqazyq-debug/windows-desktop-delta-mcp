"""Teach and replay a task's persisted layout variants in separate Windows processes."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import uuid4

if __package__:
    from . import run_upgrade_smoke as fixture_app
else:
    import run_upgrade_smoke as fixture_app


TASK = "orders.open_details"
TITLE = "Open selected order details"
LAYOUTS = ("old", "upgraded", "old", "upgraded", "unknown")


def counts(folder, layout, expected):
    seen = fixture_app.events(folder)
    wanted = {"order-detail": expected} if expected else {}
    if layout == "upgraded":
        wanted["upgrade-visible"] = 1
    fixture_app.require(seen == wanted, "fixture recorded unexpected actions", seen)
    return {"order": seen["order-detail"], "invoice": seen["invoice-detail"]}


def fresh_order(client, window, expected):
    snapshot = client.tool("inspect_window", **window, provider="uia", limit=1)
    match = client.tool("find_controls", observation_id=snapshot["observation_id"],
                        role="Edit", query=expected, exact=True)
    fixture_app.require(match["matching_count"] == 1, "expected order is missing", match)
    text = client.tool("read_element_text", observation_id=snapshot["observation_id"],
                       element_id=match["elements"][0]["id"])
    fixture_app.require(text.get("status") == "observed" and text.get("text") == expected,
                        "order number did not match", text)
    return text["text"]


def catalog(reader, app_id):
    entries = reader.tool("read_recipes", app_id=app_id, limit=100)
    return sorted(item["recipe_id"] for item in entries["recipes"] if item["name"] == TITLE)


def learn(exe, state, run_dir, source, candidate_path):
    candidate = fixture_app.approved_fixture_selector(json.loads(candidate_path.read_text(encoding="utf-8-sig")))
    fixture = state / "OrderSearch.exe"
    if not fixture.exists():
        fixture_app.compile_fixture(source, fixture)
    registered = {}
    with fixture_app.service(exe, state / "profile") as client:
        for layout, selector in (("old", fixture_app.DETAIL), ("upgraded", candidate)):
            folder = run_dir / layout
            order = "SYNTHETIC-ORDER-LEARN"
            with fixture_app.app(fixture, folder, layout, order) as window:
                page = fixture_app.context(client, window)
                page_id = page["page_id"]
                recipe = {"app_id": page["app_id"], "name": TITLE, "steps": [{
                    "op": "invoke", "page_id": page_id, "target": selector,
                    "expect": {"kind": "control_value", "page_id": page_id,
                               "target": fixture_app.RESULT, "value_param": "number"},
                }]}
                verification = str(uuid4())
                result = client.tool("verify_recipe", **window, recipe=recipe, request_id=verification,
                                     parameters={"number": order}, timeout_ms=6500)
                fixture_app.require(result.get("status") == "verified", "recipe verification failed", result)
                arguments = {"task_key": TASK, "verification_request_id": verification}
                bound = client.tool("bind_recipe_variant", **arguments)
                fixture_app.require(
                    bound.get("status") == "bound" and bound.get("recipe_id") == result["recipe_id"]
                    and bound.get("page_id") == page_id, "variant registration failed", bound,
                )
                second = client.tool("bind_recipe_variant", **arguments)
                fixture_app.require(second.get("status") == "bound" and second.get("recipe_id") == bound["recipe_id"],
                                    "repeat registration failed", second)
                registered[layout] = {
                    "app_id": page["app_id"], "page_id": page_id, "recipe_id": result["recipe_id"],
                    "selector": selector, "verification_request_id": verification,
                    "order_readback": fresh_order(client, window, order), "clicks": counts(folder, layout, 1),
                }
                print(f"Registered {layout}: {result['recipe_id']}", flush=True)
        old, new = registered["old"], registered["upgraded"]
        fixture_app.require(old["app_id"] == new["app_id"] and old["page_id"] != new["page_id"],
                            "the two layouts should belong to one application", registered)
        saved = catalog(client, old["app_id"])
        expected = sorted((old["recipe_id"], new["recipe_id"]))
        fixture_app.require(len(set(expected)) == 2 and all(recipe_id in saved for recipe_id in expected),
                            "both recipes must be preserved", saved)
    return {"registered": registered, "catalog_ids": saved, "candidate_source_sha256": sha256(
        candidate_path.read_bytes()).hexdigest()}


def guarded_args(selection, number, request):
    return {
        "recipe_id": selection["recipe_id"], "request_id": request, "parameters": {"number": number},
        "variant_task_key": TASK, "variant_page_id": selection["page_id"], "timeout_ms": 6500,
    }


def replay(exe, state, run_dir):
    fixture = state / "OrderSearch.exe"
    if not fixture.is_file():
        raise ValueError("The learn phase must create the persistent fixture first.")
    rounds = []
    ids = {}
    saved = None
    previous = None
    stale_check = None
    for index, layout in enumerate(LAYOUTS):
        folder = run_dir / f"{index + 1}-{layout}"
        number = f"SYNTHETIC-ORDER-PLAY-{index + 1:02}"
        with (fixture_app.service(exe, state / "profile", readonly=True) as reader,
              fixture_app.service(exe, state / "profile") as client,
              fixture_app.app(fixture, folder, layout, number) as window):
            selected = reader.tool("select_recipe_variant", task_key=TASK, provider="uia", **window)
            counts(folder, layout, 0)
            if layout == "unknown":
                fixture_app.require(selected.get("status") == "no_match" and not selected.get("recipe_id"),
                                    "unlearned page selected a recipe", selected)
                rounds.append({"layout": layout, "selection": selected, "clicks": counts(folder, layout, 0)})
                continue
            fixture_app.require(selected.get("status") == "matched", "known page did not select a recipe", selected)
            current_catalog = catalog(reader, selected["app_id"])
            if saved is None:
                saved = current_catalog
            fixture_app.require(saved == current_catalog and selected["recipe_id"] in saved,
                                "verified catalog changed during replay", current_catalog)
            if index == 1:
                # A retry after restart reuses the original request, even when a different layout is open.
                prior = client.tool("run_recipe", **window, **previous)
                fixture_app.require(prior.get("status") == "verified" and prior.get("existing_request")
                                    and prior.get("recipe_id") == previous["recipe_id"],
                                    "old receipt lost across restart or page switch", prior)
                counts(folder, layout, 0)
                stale = client.tool("run_recipe", **window, **dict(previous, request_id=str(uuid4()),
                                                                   parameters={"number": number}))
                evidence = stale.get("evidence", {})
                fixture_app.require(stale.get("status") == "needs_review" and stale.get("reason") == "page_changed"
                                    and evidence.get("expected_page_id") == previous["variant_page_id"]
                                    and evidence.get("current_page_id") == selected["page_id"],
                                    "stale selection did not stop on the layout change", stale)
                stale_check = {"reason": stale.get("reason"), "status": stale["status"],
                               "expected_page_id": evidence["expected_page_id"], "current_page_id": selected["page_id"],
                               "cross_layout_retry_existing": True, "clicks": counts(folder, layout, 0)}
            args = guarded_args(selected, number, str(uuid4()))
            result = client.tool("run_recipe", **window, **args)
            fixture_app.require(result.get("status") == "verified" and result.get("recipe_id") == selected["recipe_id"],
                                "selected recipe failed", result)
            repeat = client.tool("run_recipe", **window, **args)
            fixture_app.require(repeat.get("status") == "verified" and repeat.get("existing_request"),
                                "request was not deduplicated", repeat)
            definition = reader.tool("read_recipes", recipe_id=selected["recipe_id"])["definition"]
            target = definition["steps"][0]["target"]
            if layout == "old":
                fixture_app.require(target == fixture_app.DETAIL, "old layout lost its original selector", target)
            else:
                fixture_app.approved_fixture_selector(target)
            fixture_app.require(ids.setdefault(layout, selected["recipe_id"]) == selected["recipe_id"],
                                "different recipe selected for same layout", ids)
            rounds.append({
                "layout": layout, "page_id": selected["page_id"], "recipe_id": selected["recipe_id"],
                "request_id": args["request_id"], "selector": target, "fixture_pid": window["pid"],
                "action_mcp_pid": client.process.pid, "readonly_mcp_pid": reader.process.pid,
                "order_readback": fresh_order(reader, window, number), "same_uuid_existing": True,
                "clicks": counts(folder, layout, 1),
            })
            previous = args
            print(f"Replayed {layout}: {selected['recipe_id']}", flush=True)
    fixture_app.require(len(set(ids.values())) == 2 and stale_check, "missing layout-switch evidence", rounds)
    return {"rounds": rounds, "catalog_ids": saved, "stale_selection": stale_check, "verification_calls": 0,
            "binding_calls": 0}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--phase", choices=("learn", "replay"), required=True)
    cli.add_argument("--exe", type=Path, required=True)
    cli.add_argument("--state-dir", type=Path, required=True, help="Persistent synthetic application and recipe profile")
    cli.add_argument("--candidate-selector", type=Path, help="Verified AI selector from the prior test, used for learn")
    cli.add_argument("--fixture-source", type=Path, default=Path(__file__).with_name("UpgradeFixture.cs"))
    cli.add_argument("--output", type=Path, required=True)
    args = cli.parse_args()
    if args.phase == "learn" and not args.candidate_selector:
        cli.error("learn requires --candidate-selector")
    state, exe = args.state_dir.resolve(), args.exe.resolve()
    run_dir = state / "runs" / f"{args.phase}-{uuid4().hex}"
    run_dir.mkdir(parents=True)
    if args.phase == "learn":
        report = learn(exe, state, run_dir, args.fixture_source, args.candidate_selector)
    else:
        report = replay(exe, state, run_dir)
    report.update(host=os.environ["COMPUTERNAME"], phase=args.phase, task_key=TASK, model_calls=0,
                  exe_sha256=sha256(exe.read_bytes()).hexdigest(), state_dir=str(state),
                  fixture_sha256=sha256((state / "OrderSearch.exe").read_bytes()).hexdigest(),
                  caller_pid=os.getpid(), run_dir=str(run_dir))
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Passed. Report: {args.output}", flush=True)


if __name__ == "__main__":
    main()
