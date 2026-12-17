"""Test the packaged GUI's read-only HTTP endpoint on a separate inactive Windows desktop.

The sole target is the synthetic reading fixture. No live app, user input or screenshots.
Run from a source checkout with python -m examples.run_settled_http path/to/WindowsDesktopDelta.exe.
"""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import win32con as con
import win32event
import win32gui
import win32job
import win32process
import win32service

from .reading_fixture import START_DELAY, REMOVE_PANEL
from .run_learning_replay import child, desktop_name

HOST = "127.0.0.1"
PROTOCOL = "2025-06-18"


def require(ok, operation):
    if not ok:
        raise RuntimeError(operation)


def rpc(port, method, params):
    key = uuid4().hex
    data = {"jsonrpc": "2.0", "method": method, "params": params}
    if method != "notifications/initialized":
        data["id"] = key
    connection = HTTPConnection(HOST, port, timeout=12)
    try:
        connection.request("POST", "/read-only/mcp", json.dumps(data), {
            "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL})
        response = connection.getresponse()
        raw = response.read()
        if "id" not in data:
            require(response.status in {200, 202}, method)
            return
        require(response.status == 200, method)
        payload = json.loads(raw)
        require(payload.get("id") == key and "result" in payload, method)
        return payload["result"]
    finally:
        connection.close()


def request(port, name, **args):
    result = rpc(port, "tools/call", {"name": name, "arguments": args})
    require(not result.get("isError") and "structuredContent" in result, name)
    return result["structuredContent"]


def verify(port, target):
    rpc(port, "initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                            "clientInfo": {"name": "delta-owned-http", "version": "1"}})
    rpc(port, "notifications/initialized", {})
    tools = rpc(port, "tools/list", {})["tools"]
    require(tools and all(t["annotations"]["readOnlyHint"] for t in tools), "read-only endpoint")
    require(request(port, "desktop_overview", context_only=True) == {"status": "station_visible"}, "station")
    hwnd, pid = target["hwnd"], target["pid"]
    window = {"hwnd": hwnd, "pid": pid, "provider": "win32"}
    captured = request(port, "inspect_window", **window)
    inside = next(row for row in captured["elements"] if row["text"] == "Loading")
    require(inside["parent_id"] and any(row["text"] == "Ready for review" and
            row["parent_id"] != inside["parent_id"] for row in captured["elements"]), "fixture scope")
    scoped = request(port, "inspect_window", **window, observation_id=captured["observation_id"],
                     parent_id=inside["parent_id"])
    require(scoped["matching_count"] == 1, "panel")
    options = {"since_version": scoped["version"], "interval_ms": 100, "settle_ms": 220,
               "ready_text": "Ready for review", "timeout_ms": 3000}
    require(win32process.GetWindowThreadProcessId(hwnd)[1] == pid, "fixture ownership")
    win32gui.PostMessage(hwnd, START_DELAY, 0, 0)
    with ThreadPoolExecutor(max_workers=1) as pool:
        start = monotonic()
        waiting = pool.submit(request, port, "wait_for_control_change", **options)
        sleep(.20)
        sent = monotonic()
        status = request(port, "desktop_overview", context_only=True)
        elapsed = round((monotonic() - sent) * 1000)
        require(status == {"status": "station_visible"} and not waiting.done(), "concurrent status request")
        result = waiting.result(timeout=6)
    total = round((monotonic() - start) * 1000)
    require(result.get("settled") and result["status"] == "changed" and
            result["view"]["base_version"] == scoped["version"], "settled delta")
    # Bound both sides using the server's measured duration and the
    # client's wall clock. A request that merely outruns a queued wait
    # cannot qualify as a concurrent observation.
    require(total - result["elapsed_ms"] < (sent - start) * 1000 and
            (monotonic() - sent) * 1000 > elapsed, "overlapping requests")
    rows = result["view"]["upserted"]
    require(len(rows) == 1 and rows[0]["id"] == inside["id"] and rows[0]["text"] == options["ready_text"],
            "panel change")
    require(win32process.GetWindowThreadProcessId(hwnd)[1] == pid, "fixture ownership")
    win32gui.SendMessage(hwnd, REMOVE_PANEL, 0, 0)
    removed = request(port, "wait_for_control_change", **{**options, "since_version": result["view"]["version"]})
    require(removed == {"status": "resync_required", "reason": "parent_unavailable"}, "parent disappeared")
    return dict(synthetic=True, private_desktop=True, read_only=True, transport="streamable_http",
                status_while_waiting_ms=elapsed, total_wait_ms=total, server_wait_ms=result["elapsed_ms"],
                samples=result["samples_this_call"],
                stable_for_ms=result["stable_for_ms"], delta_rows=len(rows), parent_loss=removed["reason"])


def wait_file(path, proc):
    for _ in range(320):
        if path.is_file():
            return path.read_text(encoding="utf-8")
        require(win32event.WaitForSingleObject(proc, 0) == con.WAIT_TIMEOUT, "premature exit")
        sleep(.10)
    raise TimeoutError("Private app did not start")


def run(name, program, tmp):
    require(name.startswith("DeltaHTTP_") and desktop_name() == name, "private desktop required")
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        port = probe.getsockname()[1]
    job = win32job.CreateJobObject(None, "DeltaTest_" + uuid4().hex)
    try:
        limits = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        limits["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, limits)
        with child([program, "--read-only", "--port", port], name) as (app, _):
            win32job.AssignProcessToJobObject(job, app)
            try:
                owned = wait_file(tmp / "Windows Desktop Delta" / "port.txt", app)
                require(int(owned) == port, "private port mismatch")
                command = [sys.executable, "-B", "-c",
                           "from unittest.mock import patch\nfrom pathlib import Path\n"
                           "from examples.reading_fixture import run\nimport sys\n"
                           "with patch('win32gui.SetForegroundWindow'): run(Path(sys.argv[1]))", tmp]
                # Virtual environments can start a Python redirector. Restrict
                # the form owner to a new member of our private child job.
                before = set(win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList))
                with child(command, name) as (fixture, _):
                    win32job.AssignProcessToJobObject(job, fixture)
                    data = json.loads(wait_file(tmp / "fixture.json", fixture))
                    handle = data["hwnd"]
                    thread, owner = win32process.GetWindowThreadProcessId(handle)
                    members = set(win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList))
                    require(owner == data["pid"], "fixture PID mismatch")
                    require(owner in members - before, "fixture job mismatch")
                    require(desktop_name(thread) == name, "fixture desktop mismatch")
                    try:
                        report = verify(port, data)
                    finally:
                        if win32gui.IsWindow(handle) and win32process.GetWindowThreadProcessId(handle)[1] == owner:
                            win32gui.PostMessage(handle, con.WM_CLOSE, 0, 0)
                        require(win32event.WaitForSingleObject(fixture, 5000) == 0, "fixture shutdown")
            finally:
                pids = win32job.QueryInformationJobObject(job, win32job.JobObjectBasicProcessIdList)

                def close(hwnd, _):
                    tid, pid = win32process.GetWindowThreadProcessId(hwnd)
                    if (pid in pids and win32gui.GetClassName(hwnd) == "TkTopLevel"
                            and win32gui.IsWindowVisible(hwnd) and desktop_name(tid) == name):
                        win32gui.PostMessage(hwnd, con.WM_CLOSE, 0, 0)
                    return True

                win32gui.EnumWindows(close, None)
                if win32event.WaitForSingleObject(app, 15000) != 0:
                    win32job.TerminateJobObject(job, 2)
                    raise TimeoutError("Private launcher did not exit")
            require(win32process.GetExitCodeProcess(app) == 0, "launcher exit")
    finally:
        job.Close()
    return {**report, "ok": True, "gui_closed": True, "sha256": sha256(program.read_bytes()).hexdigest()}


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("program", type=Path)
    args = ap.parse_args()
    program = args.program.resolve(strict=True)
    if name := os.environ.get("DELTA_HTTP_DESKTOP"):
        target = Path(os.environ["LOCALAPPDATA"])
        try:
            report = run(name, program, target)
        except Exception as exc:
            report = {"ok": False, "error": type(exc).__name__, "stage": str(exc)[:90]}
        with (target / "test-result.json").open("x", encoding="utf-8") as output:
            json.dump(report, output)
        return
    name = "DeltaHTTP_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desktop = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="delta-http-") as profile:
            env = {**os.environ, "LOCALAPPDATA": profile, "TEMP": profile, "TMP": profile,
                   "DELTA_HTTP_DESKTOP": name, "PYTHONUTF8": "1"}
            command = [sys.executable, "-B", "-m", "examples.run_settled_http", program]
            with child(command, name, env) as (proc, _):
                require(win32event.WaitForSingleObject(proc, 100000) == 0, "test timeout")
                require(win32process.GetExitCodeProcess(proc) == 0, "private desktop")
            report = json.loads((Path(profile) / "test-result.json").read_bytes())
    finally:
        desktop.CloseDesktop()
    print(json.dumps(report))
    raise SystemExit(int(not report["ok"]))


if __name__ == "__main__":
    main()
