"""Probe a fully obscured target using only our own inactive Windows test desktop.

No input injection, activation requests, desktop switching or screen capture.
The two synthetic windows belong to separate processes. Each assertion uses
a fresh control snapshot or the fixture's independently recorded action log.
"""
import argparse
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback
from uuid import uuid4

import win32con as con
import win32event
import win32gui as gui
import win32process
import win32service

from .run_learning_replay import child, desktop_name
from .run_upgrade_smoke import require, service


def build(root):
    net = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    for kind in ("WinForms", "WPF"):
        libs = ["/r:System.Drawing.dll", "/r:System.Windows.Forms.dll"]
        if kind == "WPF":
            libs = ["/define:WPF", "/r:System.Xaml.dll"]
            libs.extend("/r:" + str(net/"WPF"/(dll+".dll")) for dll in
                        ("PresentationCore", "PresentationFramework", "WindowsBase", "UIAutomationTypes"))
        subprocess.run([str(net/"csc.exe"), "/nologo", "/target:winexe", "/out:"+str(root/(kind+".exe")),
                        *libs, str(Path(__file__).with_name("CoveredFixture.cs"))],
                       check=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=30)


@contextmanager
def launch(desktop, root, kind, folder, role):
    process_kind = "WinForms" if kind == "Native" else kind
    command = "native" if kind == "Native" else role
    with child([root / (process_kind + ".exe"), folder, command], desktop) as (_, pid):
        until = monotonic() + 12
        while monotonic() < until:
            try:
                hwnd = int((folder / role).read_text())
                break
            except (OSError, ValueError):
                sleep(.04)
        else:
            raise TimeoutError("Fixture did not open")
        tid, owner = win32process.GetWindowThreadProcessId(hwnd)
        require(owner == pid and desktop_name(tid) == desktop and gui.IsWindowVisible(hwnd), "Unknown target")
        yield hwnd, pid


def log(folder, key):
    file = folder / key
    return file.read_text("utf-8-sig").splitlines() if file.exists() else []


def measure(client, target, shield, folder, kind, provider):
    hwnd, pid = target
    cover, _ = shield
    before = log(folder, "activation")
    foreground = gui.GetForegroundWindow()
    checks = 0
    foreground_changes = 0

    def guarded():
        nonlocal checks, foreground_changes
        require(gui.IsWindow(hwnd) and gui.IsWindow(cover) and gui.IsWindowVisible(cover), "Fixture closed")
        require(not gui.IsIconic(hwnd) and not gui.IsIconic(cover), "Unexpected minimized window")
        require(hwnd != foreground, "Target initially in foreground")
        if gui.GetForegroundWindow() != foreground:
            foreground_changes += 1
        l, t, r, b = gui.GetWindowRect(hwnd)
        x, y, u, v = gui.GetWindowRect(cover)
        require(x <= l < r <= u and y <= t < b <= v, "Incomplete coverage")
        windows = []
        gui.EnumWindows(lambda w, _: windows.append(w) or True, None)
        require(cover in windows and hwnd in windows and windows.index(cover) < windows.index(hwnd),
                "Cover is not above target")
        require(gui.WindowFromPoint(((l+r)//2, (t+b)//2)) == cover, "Cover did not pass hit testing")
        checks += 1

    def view():
        guarded()
        snapshot = client.tool("inspect_window", hwnd=hwnd, pid=pid, provider=provider)
        require("elements" in snapshot, "No controls returned", snapshot)
        return snapshot

    def locate(snapshot, role, action):
        options = [e for e in snapshot["elements"] if e["role"] == role and action in e["actions"]
                   and (role != "Button" or e["text"] == "Apply")]
        require(len(options) == 1, "Unique target required", snapshot["elements"])
        return options[0]

    sample = "DELTA-" + kind + "-" + provider
    snap = view()
    if kind == "WinForms" and provider == "win32" and not any(
            e["role"] == "Edit" and "set_text" in e["actions"] for e in snap["elements"]):
        require(not log(folder, "clicks"), "Unexpected activation of an unsupported control")
        return dict(app=kind, provider=provider, covered_checks=checks, status="edit_not_exposed",
                    button_invocations=0)
    field = locate(snap, "Edit", "set_text")
    guarded()
    change = client.tool("act", observation_id=snap["observation_id"], element_id=field["id"],
                         kind="set_text", value=sample)
    require(change.get("status") == "dispatched", "Set value failed", change)
    fresh = view()
    require(locate(fresh, "Edit", "set_text")["text"] == sample, "Input readback mismatch", fresh)
    after_edit = log(folder, "activation")
    button = locate(fresh, "Button", "invoke")
    guarded()
    invoke = client.tool("act", observation_id=fresh["observation_id"], element_id=button["id"], kind="invoke")
    require(invoke.get("status") == "dispatched", "Invoke failed", invoke)
    sleep(.35)
    end = view()
    require(any(e["text"] == "Applied " + sample for e in end["elements"]), "Missing result", end)
    require(log(folder, "clicks") == [sample], "Unexpected click count")
    guarded()
    return dict(app=kind, provider=provider, covered_checks=checks, edit_readback=True,
                button_invocations=1, result_readback=True,
                edit_activations=len(after_edit)-len(before),
                invoke_activations=len(log(folder, "activation"))-len(after_edit),
                foreground_change_samples=foreground_changes,
                foreground="cover" if foreground == cover else "none" if not foreground else "other")


def exercise(root, name, exe):
    build(root)
    rows = []
    with service(exe, root/"profile") as client:
        for kind, provider in (("WinForms", "uia"), ("WinForms", "win32"), ("Native", "win32"), ("WPF", "uia")):
            folder = root / (kind + "-" + provider)
            folder.mkdir()
            with launch(name, root, kind, folder, "target") as target, \
                    launch(name, root, "WinForms", folder, "cover") as cover:
                sleep(.45)
                rows.append(measure(client, target, cover, folder, kind, provider))
    return {"exe_sha256": sha256(exe.read_bytes()).hexdigest(), "inactive_desktop": True, "tests": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    output = args.output.resolve()
    if name := os.environ.get("DELTA_COVERED_TEST"):
        if not name.startswith("DeltaFixture_") or desktop_name() != name:
            raise RuntimeError("Private desktop required")
        tmp = Path(os.environ["TEMP"])
        try:
            with TemporaryDirectory(dir=tmp) as work:
                data = exercise(Path(work), name, exe)
            with output.open("x", encoding="utf-8") as log_file:
                log_file.write(json.dumps(data, indent=2)+"\n")
        except Exception:
            (tmp / "failure.log").write_text(traceback.format_exc(), encoding="utf-8")
            raise
        return
    if output.exists():
        raise FileExistsError(output)
    name = "DeltaFixture_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desk = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="delta-covered-") as temp:
            env = {**os.environ, "LOCALAPPDATA": temp, "TEMP": temp, "TMP": temp,
                   "PYTHONUTF8": "1", "DELTA_COVERED_TEST": name}
            cmd = [sys.executable, "-B", "-m", "examples.run_background_demo", "--exe", exe, "--output", output]
            with child(cmd, name, env) as (handle, _):
                if win32event.WaitForSingleObject(handle, 180000) != 0:
                    raise TimeoutError("Private desktop check timed out")
                error = Path(temp) / "failure.log"
                if error.is_file():
                    raise RuntimeError(error.read_text("utf-8"))
                require(win32process.GetExitCodeProcess(handle) == 0, "Private desktop check failed")
            print(output.read_text("utf-8"))
    finally:
        desk.CloseDesktop()


if __name__ == "__main__":
    main()
