"""Exercise a bundled MCP with synthetic WPF windows. No physical clicks or keyboard input."""

import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

if __package__:
    from .run_upgrade_smoke import app, context, events, require, service
else:
    from run_upgrade_smoke import app, context, events, require, service


PARAMS = {"query": "SYNTH-QUERY", "number": "SYNTH-0027"}
DATA = {"record": PARAMS["number"], "amount": "125.40", "units": 7, "due": "2026-12-31",
        "approved": True, "region": "West"}
TASK = "orders.lookup"
ROW = {"role": "Group", "automation_id": "row"}


def compile_wpf(source, target):
    base = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    refs = ["/r:" + str(base / "WPF" / (name + ".dll")) for name in
            ("WindowsBase", "PresentationCore", "PresentationFramework", "UIAutomationTypes", "UIAutomationProvider")]
    subprocess.run([str(base / "csc.exe"), "/nologo", "/target:winexe", "/out:" + str(target),
                    "/r:System.Xaml.dll", *refs, str(source)], check=True, creationflags=subprocess.CREATE_NO_WINDOW)


def target(key, role="Edit"):
    return {"role": role, "automation_id": key}


def output_plan():
    return {"fields": [
        {"key": "record", "target": target("record"), "equals_param": "number"},
        {"key": "amount", "target": target("amount"), "type": "decimal"},
        {"key": "units", "target": target("units"), "type": "integer"},
        {"key": "due", "target": target("due"), "type": "date"},
        {"key": "approved", "target": target("approved", "CheckBox"), "attribute": "checked", "type": "boolean"},
        {"key": "region", "target": target("region", "ComboBox")},
    ]}


def query_recipe(app_id, pages):
    def read():
        return {"op": "read_fields", "page_id": pages["one"], "plan": output_plan()}

    def continue_to_detail(case, control):
        step = {"op": "invoke", "page_id": pages[case], "target": control, "expect": {
            "kind": "control_value", "target": target("record"), "page_id": pages["one"], "value_param": "number",
        }}
        if case in ("multi", "upgraded"):
            step["row_match"] = {"row": ROW, "key": target("number"), "value_param": "number"}
        return step

    return {
        "app_id": app_id, "source": "manual", "name": "Look up an order by exact number",
        "steps": [
            {"op": "set_text", "page_id": pages["home"], "target": target("filter"), "value_param": "query"},
            {"op": "invoke", "page_id": pages["home"], "target": target("query", "Button"),
             "expect": {"kind": "branch", "loading_pages": [pages["loading"]], "cases": [
                 {"name": "one", "page_id": pages["one"], "marker": target("ready", "Text"), "next_step": 3},
                 {"name": "conflict", "page_id": pages["one"], "marker": target("conflict", "Text"), "next_step": "end"},
                 {"name": "empty", "page_id": pages["empty"], "marker": target("empty", "Text"), "next_step": "end"},
                 {"name": "multi", "page_id": pages["multi"], "next_step": 4},
                 {"name": "upgraded", "page_id": pages["upgraded"], "next_step": 6},
                 {"name": "prompt", "page_id": pages["prompt"], "next_step": 8},
             ]}},
            read(),
            continue_to_detail("multi", target("details", "Button")), read(),
            continue_to_detail("upgraded", {**target("details", "Button"), "within": target("orders", "Group")}), read(),
            continue_to_detail("prompt", target("ack", "Button")), read(),
        ],
    }


def check_table(client, window, page):
    plan = {"tables": [{"key": "orders", "row": ROW, "limit": 1,
                        "columns": [{"key": "num", "target": target("number")}]}]}
    def read(**args):
        value = client.tool("read_fields", **window, app_id=page["app_id"], page_id=page["page_id"], plan=plan, **args)
        require(value["status"] == "read", "table unavailable", value)
        return value["output"]["tables"]["orders"]

    first = read()
    require((first["scope"], first["observed_rows"], first["next_offset"]) == ("observed_only", 2, 1),
            "first page invalid", first)
    plan["tables"][0]["offset"] = first["next_offset"]
    second = read(expected_versions={"orders": first["version"]})
    require(second["rows"] == [{"num": PARAMS["number"]}] and second["next_offset"] is None,
            "second page invalid", second)
    stale = client.tool("read_fields", **window, app_id=page["app_id"], page_id=page["page_id"],
                        plan=plan, expected_versions={"orders": "0"*32})
    require(stale.get("reason") == "table_changed" and "output" not in stale, "stale page accepted", stale)
    plan["tables"][0]["offset"] = 0
    plan["tables"][0]["columns"][0]["equals_param"] = "number"
    selected = read(parameters={"number": PARAMS["number"]})
    require(selected["matched_rows"] == 1 and selected["rows"] == second["rows"], "wrong row", selected)


def prepare(root, fixture, client):
    pages = {}
    app_id = None
    for name in ("home", "one", "multi", "upgraded", "empty", "prompt", "loading"):
        with app(fixture, root / ("probe-" + name), "one" if name == "home" else "preview-" + name) as window:
            page = context(client, window)
            require(app_id in (None, page["app_id"]), "app identity changed")
            pages[name], app_id = page["page_id"], page["app_id"]
            if name == "multi":
                check_table(client, window, page)
            elif name == "one":
                hidden = client.tool("read_fields", **window, app_id=app_id, page_id=pages[name], timeout_ms=500,
                                     plan={"fields": [{"key": "secret", "target": target("protectedField")}]})
                require(hidden["status"] == "unavailable" and "DO-NOT-RETURN" not in str(hidden), "password read", hidden)
    require(len(set(pages.values())) == len(pages), "unintended page alias", pages)
    return query_recipe(app_id, pages)


class Trials:
    def __init__(self, root, fixture, recipe):
        self.root = root
        self.fixture = fixture
        self.recipe = recipe
        self.recipe_id = None
        self.rows = []

    def run(self, client, mode, *, verify=None, reason=None, branch=None, parameters=None, timeout=6500,
            bind=False, expect_events=None, request_id=None):
        folder = self.root / (mode + "-" + uuid4().hex)
        with app(self.fixture, folder, mode) as window:
            uid = request_id or str(uuid4())
            args = dict(**window, parameters=parameters or PARAMS, request_id=uid, timeout_ms=timeout)
            if verify:
                name = "verify_recipe"
                args.update(recipe=self.recipe, verify_path=[verify])
            else:
                name = "run_recipe"
                found = client.tool("select_recipe_variant", **window, task_key=TASK)
                require(found.get("recipe_id") == self.recipe_id, "binding mismatch", found)
                args.update(recipe_id=self.recipe_id, variant_task_key=TASK, variant_page_id=found["page_id"])
            result = client.tool(name, **args)
            require(result.get("reason") == reason and result["status"] == ("needs_review" if reason else "verified"),
                    mode + " unexpected outcome", result)
            if bind:
                binding = client.tool("bind_recipe_variant", task_key=TASK, verification_request_id=uid)
                require(binding["status"] == "bound", "cannot bind path", binding)
                self.recipe_id = binding["recipe_id"]
            if branch:
                require(result["branch_choices"][-1]["case"] == branch, "wrong branch", result)
            if not reason and (verify or branch) != "empty":
                require(result.get("output", {}).get("fields") == DATA, "wrong fields", result)
            else:
                require("output" not in result, "unexpected output", result)
            again = client.tool(name, **args)
            stored = client.tool("read_recipes", request_id=uid)
            require(again == {**stored, "existing_request": True}, "retry changed receipt", again)
            require("output" not in stored and not any(s in str(stored) for s in PARAMS.values()),
                    "runtime value stored", stored)
            if reason in {"row_missing", "ambiguous_row", "value_unconfirmed"}:
                evidence = stored.get("evidence", {})
                require(evidence.get("row_match", {}).get("value_param") == "number" and
                        evidence.get("last_verified_step") == {"step": 2, "op": "invoke"} and
                        evidence.get("failed_step") == 4, "missing row lookup diagnostics", stored)
                require("ABSENT-99" not in str(stored), "private lookup key in receipt")
            if "output" in result:
                require(again["next_action"] == "read_recipe_output", "transient result silently lost", again)
                if mode in ("one", "upgraded"):
                    recovered = client.tool("read_recipe_output", **window, request_id=uid, parameters=PARAMS)
                    require(recovered.get("fresh_read") and recovered.get("output") == result["output"],
                            "fresh read failed", recovered)
                    mismatch = client.tool("read_recipe_output", **window, request_id=uid,
                                           parameters={**PARAMS, "number": "DIFFERENT"})
                    require(mismatch["status"] == "request_conflict", "mismatched arguments accepted")
            expected = Counter(query=1)
            expected.update(expect_events or {})
            observed = events(folder)
            require(observed == expected, "duplicate or unexpected action", observed)
            row = {"mode": mode, "op": name, "result": reason or "verified", "events": dict(observed),
                   "steps": result.get("verified_steps"), "elapsed_ms": result.get("elapsed_ms"),
                   "retry": again["next_action"]}
            print(json.dumps(row), flush=True)
            self.rows.append(row)

    def interrupt(self, exe, profile):
        """Stop only our private child process tree after the fixture observes the query."""
        import win32api
        import win32con
        import win32job

        folder = self.root / "interrupt"
        scratch = self.root / "worker-temp"
        scratch.mkdir()
        with app(self.fixture, folder, "interrupt") as window:
            args = dict(**window, parameters=PARAMS, request_id=str(uuid4()), timeout_ms=10000,
                        recipe_id=self.recipe_id, variant_task_key=TASK,
                        variant_page_id=self.recipe["steps"][0]["page_id"])
            job = win32job.CreateJobObject(None, "Local\\DesktopDelta-Test-" + uuid4().hex)
            # The child blocks on stdin until it belongs to this otherwise empty job.
            with subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "--worker", str(exe), str(profile)],
                stdin=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
                env={**os.environ, "TEMP": str(scratch), "TMP": str(scratch)},
            ) as child:
                try:
                    handle = win32api.OpenProcess(win32con.PROCESS_SET_QUOTA | win32con.PROCESS_TERMINATE,
                                                  False, child.pid)
                    try:
                        win32job.AssignProcessToJobObject(job, handle)
                    finally:
                        handle.Close()
                    child.stdin.write(json.dumps(args) + "\n")
                    child.stdin.close()
                    deadline = monotonic() + 45
                    while not events(folder)["query"]:
                        require(child.poll() is None and monotonic() < deadline, "worker did not dispatch")
                        sleep(.025)
                finally:
                    win32job.TerminateJobObject(job, 77)
                    job.Close()
                    if not child.stdin.closed:
                        child.stdin.close()
                    child.wait(8)
            with service(exe, profile) as restarted:
                before = restarted.tool("read_recipes", request_id=args["request_id"])
                require(before["status"] == "running" and before["step"] == 2, "lost dispatch intent", before)
                again = restarted.tool("run_recipe", **args)
                require(again.get("existing_request") and again.get("reason") == "interrupted_run"
                        and again.get("verified_steps") == [1], "unsafe recovery", again)
                require(restarted.tool("run_recipe", **args) == again, "recovery not stable")
            require(events(folder) == Counter(query=1), "duplicate after restart", events(folder))
            self.rows.append({"mode": "interrupt", "op": "run_recipe", "result": again["reason"],
                              "phase": before["phase"], "events": {"query": 1}, "retry": again["next_action"]})
            print(json.dumps(self.rows[-1]), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    with TemporaryDirectory(prefix="Delta-WPF-") as tmp:
        root = Path(tmp)
        fixture, profile = root / "Orders.exe", root / "settings"
        compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
        with service(exe, profile) as client:
            recipe = prepare(root, fixture, client)
            trials = Trials(root, fixture, recipe)
            trials.run(client, "one", verify="one", bind=True)
            trials.run(client, "multi", reason="branch_not_verified", branch="multi")
            trials.run(client, "multi", verify="multi", expect_events={"correct": 1})
            trials.run(client, "upgraded", verify="upgraded", expect_events={"correct": 1})
            trials.run(client, "empty", verify="empty")
            trials.run(client, "prompt", verify="prompt", expect_events={"dismiss": 1})
        with service(exe, profile) as client:
            detail = client.tool("read_recipes", recipe_id=trials.recipe_id)
            require(len(detail.get("verified_paths", [])) == 5, "incomplete proofs", detail)
            trials.run(client, "upgraded", branch="upgraded", expect_events={"correct": 1})
            trials.run(client, "multi", branch="multi", expect_events={"correct": 1})
            trials.run(client, "empty", branch="empty")
            if not args.quick:
                trials.run(client, "prompt", branch="prompt", expect_events={"dismiss": 1})
                trials.run(client, "one", branch="one")
                trials.run(client, "late", branch="one")
                trials.run(client, "duplicate", reason="ambiguous_row")
                trials.run(client, "multi", parameters={**PARAMS, "number": "ABSENT-99"}, reason="row_missing")
                trials.run(client, "upgraded", verify="multi", reason="verification_path_mismatch")
                trials.run(client, "ambiguous", reason="ambiguous_branch")
                trials.run(client, "unknown", timeout=2400, reason="unknown_branch")
                trials.run(client, "loading", timeout=2400, reason="branch_loading_timeout")
                trials.run(client, "mismatch", timeout=2400, reason="value_unconfirmed", expect_events={"correct": 1})
        if not args.quick:
            trials.interrupt(exe, profile)
        databases = list(profile.rglob("recipes.sqlite3"))
        require(len(databases) == 1, "test profile does not contain the expected receipt database")
        for path in profile.rglob("*.sqlite3*"):
            blob = path.read_bytes()
            for text in [*PARAMS.values(), "DO-NOT-RETURN", DATA["amount"], DATA["due"], "NOT-THE-REQUEST"]:
                require(text.encode() not in blob and text.encode("utf-16le") not in blob, "value found in DB")
        report = {"sha256": sha256(exe.read_bytes()).hexdigest(), "fixture": "WPF",
                  "table_paging": True, "password_excluded": True, "runtime_data_absent": True,
                  "verified_paths": 5, "restart": True, "trials": trials.rows}
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--worker":
        arguments = json.loads(sys.stdin.readline())
        with service(Path(sys.argv[2]), Path(sys.argv[3])) as connection:
            connection.tool("run_recipe", **arguments)
    else:
        main()
