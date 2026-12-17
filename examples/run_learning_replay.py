"""Reproduce the graph benchmark without switching desktops, touching the real pointer or using a work app.

Run with python -m examples.run_learning_replay --output replay.json on Windows. This is a simulation.
Only the foreground HWND and pointer poll results are synthetic. Real WinForms and WPF controls,
UI Automation providers, WinEvents, the foreground worker and SQLite stores run on a private desktop.
Use run_learning_benchmark on a dedicated test machine to validate real input and the packaged MCP.
"""
import argparse
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import sleep
import traceback
from unittest.mock import patch
from uuid import uuid4

import win32api
import win32con as con
import win32event
import win32gui as gui
import win32process as process
import win32service as service

from .learning_apps import Fixture, check_own, prepare
from .run_learning_benchmark import exercise, require


def desktop_name(tid=None):
    current = service.GetThreadDesktop(tid or win32api.GetCurrentThreadId())
    return service.GetUserObjectInformation(current, service.UOI_NAME)


@contextmanager
def child(command, name, env=None):
    startup = process.STARTUPINFO()
    startup.lpDesktop = name
    handle, thread, pid, _ = process.CreateProcess(
        None, subprocess.list2cmdline(list(map(str, command))), None, None, False,
        con.CREATE_NO_WINDOW, env, None, startup)
    thread.Close()
    try:
        yield handle, pid
    finally:
        if win32event.WaitForSingleObject(handle, 0) == con.WAIT_TIMEOUT:
            win32api.TerminateProcess(handle, 3)
            win32event.WaitForSingleObject(handle, 5000)
        handle.Close()


class Replay:
    def __init__(self, name, *, compare_headings=False):
        require(name.startswith("DeltaFixture_") and desktop_name() == name, "Expected a private fixture desktop")
        self.name = name
        self.compare_headings = compare_headings
        self.focus = self.pid = None
        self.down = False
        self.point = (0, 0)

    @contextmanager
    def launch(self, root, name, config, index, *, generation):
        folder = prepare(root, name, config, index, generation)
        with child([root / (name+".exe"), folder], self.name) as (handle, app_pid):
            class Instance:
                pid = app_pid

                @staticmethod
                def poll():
                    if win32event.WaitForSingleObject(handle, 0) != con.WAIT_TIMEOUT:
                        return process.GetExitCodeProcess(handle)
                    return None

            app = Fixture(name, Instance(), folder)
            tid, pid = process.GetWindowThreadProcessId(app.state["hwnd"])
            require(pid == app_pid and desktop_name(tid) == self.name, "Unexpected fixture desktop")
            yield app

    def foreground(self):
        hwnd = self.focus
        if hwnd and gui.IsWindow(hwnd) and gui.IsWindowEnabled(hwnd):
            return hwnd
        return 0

    @contextmanager
    def reader(self, exe, profile, apps):
        from desktop_core.map_library import MapLibrary
        from desktop_core.mcp_server import warm_native_runtime
        require(exe is None, "Replay is source only")
        warm_native_runtime()
        with ExitStack() as stack:
            for method in ("win32api.SetCursorPos", "win32api.mouse_event", "win32api.keybd_event",
                           "win32gui.SetForegroundWindow", "win32gui.PostMessage", "PIL.ImageGrab.grab"):
                stack.enter_context(patch(method, side_effect=AssertionError(method)))
            stack.enter_context(patch.object(gui, "GetForegroundWindow", self.foreground))
            stack.enter_context(patch.object(gui, "GetCursorPos", lambda: self.point))
            stack.enter_context(patch.object(gui, "WindowFromPoint", lambda p: self.focus if p == self.point else 0))
            stack.enter_context(patch.object(win32api, "GetAsyncKeyState",
                                             lambda k: 0x8000 if k == con.VK_LBUTTON and self.down else 0))
            atlas = MapLibrary(profile / "Windows Desktop Delta" / "maps")
            stack.callback(atlas.close)
            atlas.start_many([app.pid for name, app in apps.items() if name != "Outside"])
            if self.compare_headings:
                for entry in atlas.config.entries:
                    atlas.set_heading_check(entry.app_id, True)

            class ReadOnly:
                @staticmethod
                def tool(name, **kwargs):
                    require(name in {"list_page_maps", "read_page_map", "read_workflow_candidates"}, "Non-read method")
                    return getattr(atlas, name)(**kwargs)
            yield ReadOnly()

    def select(self, app):
        self.pid = app.pid
        self.focus = app.state["hwnd"]
        self.guard()

    def guard(self, *, focus=True):
        if focus and self.focus:
            check_own(self.focus, self.pid)
            require(desktop_name(process.GetWindowThreadProcessId(self.focus)[0]) == self.name, "Wrong desktop")

    def click(self, app, command, hold):
        self.guard()
        require(self.focus == app.state["hwnd"] and self.pid == app.pid, "Wrong fixture")
        self.point = (command["x"], command["y"])
        sleep(.13)
        self.down = True
        try:
            sleep(hold)
            path = app.folder / ("step-" + str(app.state["idx"]))
            tmp = path.with_suffix(".tmp")
            tmp.write_text(command["id"], encoding="utf-8")
            tmp.replace(path)
        finally:
            self.down = False

    def restore(self):
        self.down = False
        self.focus = self.pid = None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compare-headings", action="store_true", help="Opt in on the synthetic apps only")
    parser.add_argument("--cycles", type=int, choices=range(1, 11), default=2)
    parser.add_argument("--dwell", type=float, default=.9)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not .35 <= args.dwell <= 10:
        parser.error("dwell must be between 0.35 and 10 seconds")
    if name := os.environ.get("DELTA_FIXTURE_DESKTOP"):
        try:
            driver = Replay(name, compare_headings=args.compare_headings)
            with TemporaryDirectory(prefix="Delta-Replay-") as folder:
                result = exercise(Path(folder), None, args.cycles, args.dwell, None, replay=driver)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        except Exception:
            args.output.with_suffix(".error").write_text(traceback.format_exc(), encoding="utf-8")
            raise
        return
    # Do not request DESKTOP_SWITCHDESKTOP. No attempt is made to show, activate or unlock a desktop.
    name = "DeltaFixture_" + uuid4().hex
    access = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desk = service.CreateDesktop(name, 0, access, None)
    try:
        with TemporaryDirectory(prefix="Delta-Lab-") as folder:
            output = Path(folder) / "replay.json"
            env = {**os.environ, "LOCALAPPDATA": folder, "TEMP": folder, "TMP": folder,
                   "DELTA_FIXTURE_DESKTOP": name, "PYTHONUTF8": "1"}
            cmd = [sys.executable, "-m", "examples.run_learning_replay", "--output", output,
                   "--cycles", args.cycles, "--dwell", args.dwell]
            if args.compare_headings:
                cmd.append("--compare-headings")
            with child(cmd, name, env) as (handle, _):
                timeout = 120 + args.cycles * (100 + 90 * args.dwell)
                if win32event.WaitForSingleObject(handle, int(timeout * 1000)) != 0:
                    raise TimeoutError("Private replay timed out")
                error = output.with_suffix(".error")
                if error.is_file():
                    raise RuntimeError(error.read_text(encoding="utf-8"))
                require(process.GetExitCodeProcess(handle) == 0, "Replay failed to start")
            data = json.loads(output.read_text(encoding="utf-8"))
            require(data["simulated_input"], "Unexpected replay type")
            args.output.write_bytes(output.read_bytes())
            print(json.dumps(data["summary"]))
    finally:
        desk.CloseDesktop()


if __name__ == "__main__":
    main()
