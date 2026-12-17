"""Repeat the public Parcel Desk demo on an inactive Windows desktop.

Run from a source checkout with the Windows dependencies installed.
Training simulates the operator's pointer and foreground polls. The real recorder,
UI Automation, SQLite and packaged stdio server handle the rest. Only this
harness's synthetic app can receive either command. Nothing is sent to a model.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback
from uuid import uuid4

import win32con as con
import win32event
import win32process
import win32service

from .run_learning_replay import Replay, child, desktop_name
from .run_upgrade_smoke import require, service

TASK = "parcel.track"
ROUTE = ["openOrder", "trackParcel"]
VIEWS = ["list", "details", "tracking"]


def compile_fixture(root):
    csc = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(csc), "/nologo", "/target:winexe", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/out:" + str(root / "ParcelDesk.exe"),
                    str(Path(__file__).with_name("ParcelFixture.cs"))], creationflags=subprocess.CREATE_NO_WINDOW,
                   check=True, capture_output=True, timeout=30)


@contextmanager
def parcel(driver, root, number):
    spec = {key: {"title": number} for key in VIEWS}
    with driver.launch(root, "ParcelDesk", spec, 0, generation=number) as app:
        driver.select(app)
        require(app.state["order"] == number, "Incorrect fixture")
        yield app, spec
        driver.guard()
        driver.restore()


def evidence(app, folder, stage, rows):
    if folder:
        for index, row in enumerate(rows, 1):
            require(row["idx"] == index and row["page"] in VIEWS, "Unexpected fixture view")
            shutil.copyfile(app.folder / f"frame-{index}.png", folder / f"{stage}-{index}.png")


def clicks(app):
    name = app.folder / "clicks.txt"
    return name.read_text("utf-8").splitlines() if name.exists() else []


def summary(app, folder, stage, status):
    rows = [app.read(n) for n in range(1, 4)]
    require([r["page"] for r in rows] == VIEWS and clicks(app) == ROUTE, "Unexpected UI path", rows)
    require(status["status"] == "verified" and status["steps_verified"] == 2, "Unverified result", status)
    evidence(app, folder, stage, rows)
    return {"order": rows[-1]["order"], "pages": VIEWS, "status": status["status"],
            "steps_verified": status["steps_verified"], "clicks": clicks(app)}


def demonstrate(driver, root, exe, folder):
    compile_fixture(root)
    profile = root / "local"
    results = {"exe_sha256": sha256(exe.read_bytes()).hexdigest(), "simulated_training_input": True,
               "execution": "packaged MCP over stdio", "task_key": TASK}
    with parcel(driver, root, "1042") as (app, spec):
        rows = [app.state]
        with driver.reader(None, profile, {"ParcelDesk": app}) as reader:
            start = monotonic()
            while not reader.tool("read_page_map").get("page_count") and monotonic()-start < 10:
                sleep(.1)
            sleep(.6)
            for i, cmd in enumerate([*ROUTE, "backToList", *ROUTE], 1):
                rows.extend(app.step(driver, cmd, spec, .18))
                sleep(1.0)
                if i == 2:
                    first = reader.tool("read_workflow_candidates", minimum=2)
                    require(first["count"] == 0, "One pass cannot authorize or suggest this route")
            graph = reader.tool("read_page_map", include_labels=True)
            items = reader.tool("read_workflow_candidates", minimum=2, limit=25)
        require(clicks(app) == [*ROUTE, "backToList", *ROUTE], "Unexpected training actions")
        require(graph["page_count"] == 3, "Expected three pages", graph)
        choices = [v for v in items["candidates"] if v.get("status") == "candidate" and v["transitions"] == 2]
        require(len(choices) == 1, "No unique two-step draft", {"items": items, "graph": graph})
        item = choices[0]
        draft = item["draft"]
        # This fixture has an exact, pre-approved two-button allowlist. In a real
        # application review any new draft and its postconditions before verification.
        require(item["observations"] == 2 and item["requires_verification"] and not item["parameters"]
                and len(draft["steps"]) == 2 and draft["source"] == "observation", "Unexpected draft", item)
        for step, name in zip(draft["steps"], ["Open order", "Track parcel"]):
            require(step["op"] == "invoke" and step["target"].get("name") == name
                    and step["target"]["role"] == "Button" and step["expect"]["kind"] == "page_change"
                    and "method" not in step and "routes" not in step,
                    "Unsafe candidate for this example", step)
        results["learn"] = {"order": "1042", "pages": [r["page"] for r in rows],
                            "page_count": graph["page_count"], "edges": graph["edge_count"],
                            "candidates_after_first_pass": first["count"],
                            "observations": item["observations"], "verifies": item["verifies"],
                            "clicks": clicks(app), "steps": [s["target"]["name"] for s in draft["steps"]]}
        evidence(app, folder, "learn", rows)
    with service(exe, profile) as client, parcel(driver, root, "2087") as (app, _):
        proof = str(uuid4())
        checked = client.tool("verify_recipe", request_id=proof, hwnd=app.state["hwnd"], pid=app.pid,
                              recipe=draft, parameters={}, timeout_ms=10000)
        require(checked["status"] == "verified", "Verification failed", checked)
        bound = client.tool("bind_recipe_variant", task_key=TASK, verification_request_id=proof)
        require(bound["status"] == "bound" and bound["recipe_id"] == checked["recipe_id"], "Not bound", bound)
        results["verify"] = {**summary(app, folder, "verify", checked), "binding": bound["status"]}

    # The process that verified the recipe is gone. A new service gets only five tools.
    uid = str(uuid4())
    with service(exe, profile, tasks_only=True) as client, parcel(driver, root, "7316") as (app, _):
        names = {t["name"] for t in client.request("tools/list", {})["tools"]}
        require(names == {"list_tasks", "task_windows", "run_task", "read_task_status", "read_task_output"},
                "Unexpected task capabilities", sorted(names))
        request = dict(task_key=TASK, request_id=uid, hwnd=app.state["hwnd"],
                       pid=app.pid, parameters={}, timeout_ms=10000)
        outcome = client.tool("run_task", **request)
        require(outcome["status"] == "verified", "Run failed", outcome)
        results["replay"] = summary(app, folder, "replay", outcome)
        previous = clicks(app)
        repeated = client.tool("run_task", **request)
        sleep(.25)
        require(repeated["status"] == "verified" and previous == clicks(app), "Request was replayed", repeated)
        results["same_request"] = {"status": repeated["status"], "extra_clicks": len(clicks(app))-len(previous)}

    with service(exe, profile, tasks_only=True) as client, parcel(driver, root, "9000") as (app, _):
        status = client.tool("read_task_status", request_id=uid)
        require(status["status"] == "verified", "Receipt missing after restart", status)
        results["status_after_restart"] = status["status"]
        stopped = client.tool("run_task", request_id=str(uuid4()), task_key=TASK,
                              hwnd=app.state["hwnd"], pid=app.pid, parameters={}, timeout_ms=10000)
        sleep(.25)
        require(stopped["status"] == "no_match" and len(app.state["commands"]) == 2 and not clicks(app),
                "Unexpected action in changed layout", stopped)
        results["unknown_layout"] = {"order": "9000", "status": stopped["status"],
                                     "buttons": [b["label"] for b in app.state["commands"]], "clicks": clicks(app)}
        evidence(app, folder, "unknown", [app.state])
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True, help="Trusted WindowsDesktopDelta.exe for this build")
    parser.add_argument("--output", type=Path, required=True, help="New output directory for synthetic evidence")
    parser.add_argument("--frames", action="store_true", help="Save the fixture's own WinForms client area")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    output = args.output.resolve()
    if name := os.environ.get("DELTA_PARCEL_DESKTOP"):
        if not name.startswith("DeltaFixture_") or desktop_name() != name:
            raise RuntimeError("Expected the private fixture desktop")
        temp = Path(os.environ["TEMP"])
        try:
            with TemporaryDirectory(dir=temp) as folder:
                result = demonstrate(Replay(name), Path(folder), exe, output if args.frames else None)
            (output / "result.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf-8")
        except Exception:
            (temp / "parcel.error").write_text(traceback.format_exc(), encoding="utf-8")
            raise
        return
    output.mkdir(parents=True, exist_ok=False)
    name = "DeltaFixture_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desktop = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="delta-parcel-") as profile:
            env = {**os.environ, "LOCALAPPDATA": profile, "TEMP": profile, "TMP": profile,
                   "DELTA_PARCEL_DESKTOP": name, "PYTHONUTF8": "1"}
            command = [sys.executable, "-B", "-m", "examples.run_parcel_demo", "--exe", exe, "--output", output]
            if args.frames:
                command.append("--frames")
            with child(command, name, env) as (handle, _):
                if win32event.WaitForSingleObject(handle, 240000) != 0:
                    raise TimeoutError("Demo timed out")
                error = Path(profile) / "parcel.error"
                if error.is_file():
                    raise RuntimeError(error.read_text("utf-8"))
                require(win32process.GetExitCodeProcess(handle) == 0, "Demo did not finish")
            print((output / "result.json").read_text("utf-8"))
    finally:
        desktop.CloseDesktop()


if __name__ == "__main__":
    main()
