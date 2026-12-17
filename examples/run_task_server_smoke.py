"""End-to-end GUI, Streamable HTTP and Windows PowerShell test on an isolated Windows test desktop."""

import argparse
from collections import Counter
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

import win32api
import win32con
import win32event
import win32gui
import win32job
import win32process

if __package__:
    from .run_query_smoke import DATA, PARAMS, TASK, compile_wpf, prepare
    from .run_upgrade_smoke import app, events, require, service
else:
    from run_query_smoke import DATA, PARAMS, TASK, compile_wpf, prepare
    from run_upgrade_smoke import app, events, require, service


class Endpoint:
    def __init__(self, port, path):
        self.port, self.path = port, path

    def request(self, method, params, *, notification=False):
        client = HTTPConnection("127.0.0.1", self.port, timeout=35)
        obj = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            obj["id"] = str(uuid4())
        try:
            client.request("POST", self.path, json.dumps(obj).encode(), headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2025-06-18",
            })
            response = client.getresponse()
            data = response.read()
            if response.status == 404:
                return None
            require(response.status in (200, 202), "HTTP failure", [method, response.status, data[:200].decode()])
            if not notification:
                message = json.loads(data)
                require("error" not in message, "RPC failure", message.get("error"))
                return message["result"]
        finally:
            client.close()

    def tools(self):
        startup = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "DesktopDelta-QA", "version": "1"}})
        if startup is None:
            return None
        self.request("notifications/initialized", {}, notification=True)
        return self.request("tools/list", {})["tools"]

    def tool(self, name, **args):
        response = self.request("tools/call", {"name": name, "arguments": args})
        require(not response.get("isError"), "tool error", response.get("content"))
        return response["structuredContent"]


def close_gui(job):
    # Only post WM_CLOSE to the Tk window created in this private test job.
    targets = []

    def collect(hwnd, _):
        if win32gui.GetClassName(hwnd) != "TkTopLevel":
            return True
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        process = win32api.OpenProcess(0x1000, False, pid)
        try:
            found = wintypes.BOOL()
            ok = ctypes.windll.kernel32.IsProcessInJob(wintypes.HANDLE(int(process)), wintypes.HANDLE(int(job)),
                                                        ctypes.byref(found))
            if (ok and found.value and win32gui.GetWindowText(hwnd).startswith("Windows Desktop Delta")
                    and win32process.GetWindowThreadProcessId(hwnd)[1] == pid):
                targets.append(hwnd)
        finally:
            process.Close()
        return True

    win32gui.EnumWindows(collect, None)
    require(len(targets) == 1, "cannot identify private test GUI", len(targets))
    win32gui.PostMessage(targets[0], win32con.WM_CLOSE, 0, 0)


@contextmanager
def server(exe, profile, mode, *, map_pids=()):
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", 0))
        port = reserve.getsockname()[1]
    options = [arg for pid in map_pids for arg in ("--map-pid", str(pid))]
    command = subprocess.list2cmdline([str(exe), "--port", str(port)] + ([mode] if mode else []) + options)
    job = win32job.CreateJobObject(None, "Local\\Delta-GUI-" + uuid4().hex)
    process, thread, _, _ = win32process.CreateProcess(
        str(exe), command, None, None, False, subprocess.CREATE_NO_WINDOW | 4,
        {**os.environ, "LOCALAPPDATA": str(profile), "TEMP": str(profile), "TMP": str(profile)},
        str(profile), win32process.STARTUPINFO())
    try:
        win32job.AssignProcessToJobObject(job, process)
        win32process.ResumeThread(thread)
        deadline = monotonic() + 50
        while True:
            require(win32event.WaitForSingleObject(process, 0) == win32con.WAIT_TIMEOUT, "GUI exited before listen")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.3):
                    break
            except OSError:
                require(monotonic() < deadline, "GUI did not start the server", mode)
                sleep(.12)
        yield port, job
        if win32event.WaitForSingleObject(process, 0) == win32con.WAIT_TIMEOUT:
            close_gui(job)
        require(win32event.WaitForSingleObject(process, 18000) == 0, "GUI did not shut down gracefully")
    finally:
        if win32event.WaitForSingleObject(process, 0) != 0:
            win32job.TerminateJobObject(job, 78)
            win32event.WaitForSingleObject(process, 6000)
        process.Close()
        thread.Close()
        job.Close()


def ps_command(port, params, uid, window, action="run"):
    args = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
            str(Path(__file__).with_name("Invoke-DesktopRecipe.ps1").resolve()), "-TasksOnly", "-AsJson",
            "-Port", str(port), "-RequestId", uid]
    if action == "status":
        return args + ["-Status"]
    args += ["-ProcessId", str(window["pid"]), "-WindowHandle", str(window["hwnd"]),
             "-TimeoutMs", "7000", "-ParametersFile", str(params)]
    return args + (["-ReadResult"] if action == "read" else ["-TaskKey", TASK])


def run_ps(command):
    run = subprocess.run(command, capture_output=True, timeout=40, creationflags=subprocess.CREATE_NO_WINDOW)
    require(run.returncode == 0, "PowerShell client failed", run.stderr.decode("utf-8", "replace")[-700:])
    return json.loads(run.stdout)


def powershell(*args):
    return run_ps(ps_command(*args))


def prepare_tasks(port, root, fixture, params, plan):
    # Teach via the shipped PowerShell client only. A successful verification never silently registers a task.
    path = root / "definition.json"
    path.write_text(json.dumps(plan), encoding="utf-8")
    ps = ["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
          str(Path(__file__).with_name("Invoke-DesktopRecipe.ps1").resolve()), "-AsJson", "-Port", str(port)]
    for case in ("one", "multi"):
        uid = str(uuid4())
        folder = root / ("verify-" + case)
        with app(fixture, folder, case) as w:
            verified = run_ps([*ps, "-VerifyFile", str(path), "-RequestId", uid, "-VerifyPath", case,
                               "-WindowHandle", str(w["hwnd"]), "-ProcessId", str(w["pid"]),
                               "-ParametersFile", str(params), "-TimeoutMs", "7000"])
            require(verified.get("output", {}).get("fields") == DATA and verified["status"] == "verified",
                    "PowerShell verification failed", verified)
            require(events(folder) == Counter(query=1, correct=int(case == "multi")), "incorrect action count")
        if case == "one":
            require(run_ps([*ps, "-ListTasks"])["tasks"] == [], "verification silently bound a task")
            binding = run_ps([*ps, "-BindTask", TASK, "-RequestId", uid])
            require(binding.get("status") == "bound", "PowerShell bind failed", binding)
    require(run_ps([*ps, "-ListTasks"])["tasks"][0]["task_key"] == TASK, "PowerShell listing failed")
    require(run_ps([*ps, "-FindTaskWindows", "unknown"]) == {"windows": []}, "unbound windows leaked")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=Path, help="Optional synthetic payloads for offline token measurements")
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    report = {"sha256": sha256(exe.read_bytes()).hexdigest(), "transport": "GUI Streamable HTTP"}
    samples = {}
    with TemporaryDirectory(prefix="Delta-Server-") as tmp:
        root = Path(tmp)
        fixture, profile = root / "Tasks.exe", root / "settings"
        profile.mkdir()
        params = root / "args.json"
        params.write_text(json.dumps(PARAMS), encoding="utf-8")
        compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
        with server(exe, profile, None) as (port, _):
            read = Endpoint(port, "/read-only/mcp").tools()
            require(read and all(t["annotations"]["readOnlyHint"] for t in read), "first run allowed actions")
            require(Endpoint(port, "/tasks/mcp").tools() is None, "unexpected task route")
            report["default_read_tools"] = len(read)
            samples["read_only"] = read
        print("default access passed", flush=True)
        with service(exe, profile) as client:
            plan = prepare(root, fixture, client)
        with server(exe, profile, "--allow-actions") as (port, _):
            api = Endpoint(port, "/mcp")
            samples["full"] = api.tools()
            report["full_tools"] = len(samples["full"])
            require(all(t["annotations"]["readOnlyHint"] for t in Endpoint(port, "/read-only/mcp").tools()),
                    "read-only endpoint gained actions")
            require(len(Endpoint(port, "/tasks/mcp").tools()) == 5, "task endpoint missing")
            prepare_tasks(port, root, fixture, params, plan)
            report["powershell_setup"] = ["verify_one", "list_empty", "bind", "verify_multi", "list", "find_unknown"]
            with app(fixture, root / "detail", "preview-one") as window:
                samples["detail"] = api.tool("inspect_window", **window, limit=100)
                identity = api.tool("recipe_context", **window)
                samples["fields"] = api.tool("read_fields", **window, app_id=identity["app_id"],
                                             page_id=identity["page_id"], plan=plan["steps"][2]["plan"],
                                             parameters={"number": PARAMS["number"]})
                require(samples["fields"]["output"]["fields"] == DATA, "wrong typed result")
        print("full and read-only access passed", flush=True)
        with server(exe, profile, "--tasks-only") as (port, job):
            endpoint = Endpoint(port, "/tasks/mcp")
            samples["tasks"] = endpoint.tools()
            report["task_tools"] = [t["name"] for t in samples["tasks"]]
            require(set(report["task_tools"]) == {"list_tasks", "task_windows", "run_task", "read_task_status",
                                                   "read_task_output"}, "unexpected task tools")
            for path in ("/mcp", "/read-only/mcp"):
                require(Endpoint(port, path).tools() is None, "extra route available", path)
            require(endpoint.tool("list_tasks")["tasks"][0]["task_key"] == TASK, "task not found")
            require(endpoint.tool("task_windows", task_key="other")["windows"] == [], "unbound windows leaked")
            denied = endpoint.tool("run_task", task_key="other", request_id=str(uuid4()), pid=0, hwnd=0, parameters={})
            require(denied == {"status": "no_match", "next_action": "review_recipe"},
                    "unknown task attempted a window read", denied)
            report["unregistered_task"] = denied["status"]
            uid = str(uuid4())
            folder = root / "task-ps"
            with app(fixture, folder, "multi") as w:
                first = powershell(port, params, uid, w)
                require(first.get("output", {}).get("fields") == DATA, "client returned wrong data", first)
                again = powershell(port, params, uid, w)
                require(again.get("existing_request") and again["next_action"] == "read_task_output", "duplicate", again)
                status = powershell(port, params, uid, w, "status")
                require("output" not in status and status["status"] == "verified", "result in receipt", status)
                fresh = powershell(port, params, uid, w, "read")
                require(fresh.get("fresh_read") and fresh.get("output") == first["output"], "bad read", fresh)
                require(events(folder) == Counter(query=1, correct=1), "extra action", events(folder))
                report["powershell"] = {"first": first["status"], "repeat": again["next_action"],
                                        "read": fresh["status"], "events": dict(events(folder))}
            interrupted = root / "close"
            with app(fixture, interrupted, "slowMulti") as w:
                stop_uid = str(uuid4())
                with subprocess.Popen(ps_command(port, params, stop_uid, w), stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW) as child:
                    deadline = monotonic() + 20
                    while not events(interrupted)["query"]:
                        require(child.poll() is None and monotonic() < deadline, "task never dispatched")
                        sleep(.025)
                    close_gui(job)
                    child.communicate(timeout=18)
                sleep(2)
                require(events(interrupted) == Counter(query=1), "continuation sent after stop", events(interrupted))
        with service(exe, profile, readonly=True) as reader:
            stopped = reader.tool("read_recipes", request_id=stop_uid)
            require(stopped.get("reason") == "service_stopped", "service did not preserve stop receipt", stopped)
            report["stopped"] = {"reason": stopped["reason"], "events": dict(events(interrupted))}
        if args.samples:
            args.samples.write_text(json.dumps(samples, ensure_ascii=False), encoding="utf-8")
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    main()
