"""Two entry layouts, one task: collect ambiguity evidence, repair, verify, restart and replay safely."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

if __package__:
    from .run_query_smoke import PARAMS, DATA, compile_wpf, target, output_plan
    from .run_upgrade_smoke import app, context, events, require, service
    from .triage_recipe_evidence import triage
else:
    from run_query_smoke import PARAMS, DATA, compile_wpf, target, output_plan
    from run_upgrade_smoke import app, context, events, require, service
    from triage_recipe_evidence import triage


TASK = "orders.details"
NUMBER = {"number": PARAMS["number"]}


def rule(page, detail, selector, edited):
    return {"app_id": page["app_id"], "name": "Orders " + ("new" if edited else "old"),
            "source": "repair" if edited else "manual", "steps": [
                {"op": "invoke", "page_id": page["page_id"], "target": selector, "expect": {
                    "kind": "control_value", "target": target("record"), "page_id": detail, "value_param": "number"}},
                {"op": "read_fields", "page_id": detail, "plan": output_plan()}]}


def exercise(exe, root):
    profile, fixture = root / "profile", root / "Orders.exe"
    compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
    ids = {}
    selector = {"role": "Button", "name": "Details"}
    with service(exe, profile) as author:
        with app(fixture, root / "probe", "preview-one") as w:
            detail = context(author, w)["page_id"]
        for layout in ("classic", "current"):
            folder = root / ("verify-" + layout)
            with app(fixture, folder, "preview-" + layout) as w:
                page = context(author, w)
                if layout == "current":
                    absent = author.tool("select_recipe_variant", task_key=TASK, **w)
                    require(absent["status"] == "no_match", "unregistered layout selected", absent)
                    stopped = author.tool("run_recipe", **w, recipe_id=ids["classic"], parameters=NUMBER,
                                          request_id=str(uuid4()))
                    require(stopped.get("reason") == "page_changed" and not events(folder),
                            "old selector proceeded", stopped)
                    evidence = stopped["evidence"]
                    parents = sorted(c["parent"].get("automation_id", "") for c in evidence["candidates"])
                    require(evidence["selector"] == selector and evidence["matching_count"] == 2
                            and parents == ["billing", "orders"] and evidence["last_verified_step"] is None,
                            "insufficient evidence", evidence)
                    require(triage(stopped)["decision"] == "needs_ai", "guessed a parent")
                    proposal = triage(stopped, {"automation_id": "orders"})
                    require(proposal["decision"] == "propose_selector", "missing selector", proposal)
                    selector = proposal["selector"]
                uid = str(uuid4())
                draft = rule(page, detail, selector, layout == "current")
                verified = author.tool("verify_recipe", **w, recipe=draft, parameters=NUMBER, request_id=uid,
                                       timeout_ms=6000)
                require(verified.get("output", {}).get("fields") == DATA and events(folder) == Counter(correct=1),
                        "wrong verification", verified)
                bound = author.tool("bind_recipe_variant", task_key=TASK, verification_request_id=uid)
                require(bound.get("status") == "bound", "binding failed", bound)
                ids[layout] = bound["recipe_id"]
        require(len(set(ids.values())) == 2, "lost earlier rule")
    sequence = []
    with service(exe, profile, tasks_only=True) as runner:
        names = {item["name"] for item in runner.request("tools/list", {})["tools"]}
        require(names == {"run_task", "read_task_output", "read_task_status", "list_tasks", "task_windows"},
                "wrong stdio access", sorted(names))
        registered = runner.tool("list_tasks")["tasks"]
        require(len(registered) == 2 and len({i["page_id"] for i in registered}) == 2, "layout lost")
        for i, layout in enumerate(("current", "classic", "future", "classic", "current")):
            folder = root / ("run-" + str(i))
            with app(fixture, folder, "preview-" + layout) as w:
                args = dict(**w, task_key=TASK, request_id=str(uuid4()), parameters=NUMBER, timeout_ms=6000)
                result = runner.tool("run_task", **args)
                if layout == "future":
                    require(result["status"] == "no_match" and not events(folder), "unknown layout executed", result)
                else:
                    require(result.get("recipe_id") == ids[layout] and result.get("output", {}).get("fields") == DATA,
                            "incorrect layout", result)
                    repeat = runner.tool("run_task", **args)
                    require(repeat.get("existing_request") and events(folder) == Counter(correct=1),
                            "repeat sent an action", repeat)
                sequence.append({"layout": layout, "status": result["status"], "events": dict(events(folder))})
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "transport": "stdio --tasks-only",
            "repaired_with": "known parent selector", "parents": parents, "wrong_actions": 0, "ai_calls": 0,
            "registered_layouts": len(registered), "sequence": sequence}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Layouts-") as tmp:
        report = exercise(args.exe.resolve(strict=True), Path(tmp))
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
