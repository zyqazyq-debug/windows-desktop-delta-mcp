"""Compile and drive our WinForms/WPF specimens without reading any unrelated application."""

from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import subprocess
from time import monotonic, sleep

import win32api
import win32con as con
import win32gui as gui
import win32process


def compile_apps(directory, names, *, replay=False):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319"
    src = Path(__file__).with_name("LearningFixture.cs")
    for name in names:
        switches = ["/r:System.Web.Extensions.dll", "/r:System.Drawing.dll"]
        if replay:
            switches.append("/define:REPLAY")
        if name == "Stock":
            switches.extend(["/define:WPF", "/r:System.Xaml.dll"])
            switches.extend("/r:" + str(compiler / "WPF" / (dll + ".dll")) for dll in
                            ("PresentationCore", "PresentationFramework", "WindowsBase", "UIAutomationTypes",
                             "UIAutomationProvider"))
        else:
            switches.append("/r:System.Windows.Forms.dll")
        subprocess.run([str(compiler / "csc.exe"), "/nologo", "/target:winexe", "/out:" + str(directory / (name+".exe")),
                        *switches, str(src)], check=True, creationflags=subprocess.CREATE_NO_WINDOW)


class LastInput(ctypes.Structure):
    _fields_ = [("size", wintypes.UINT), ("tick", wintypes.DWORD)]


def last_input():
    state = LastInput()
    state.size = ctypes.sizeof(LastInput)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(state)):
        raise ctypes.WinError()
    return state.tick


def idle():
    return (ctypes.windll.kernel32.GetTickCount() - last_input()) & 0xffffffff


def check_own(hwnd, pid):
    if not hwnd or not gui.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        raise RuntimeError("Lost fixture ownership")


class Desktop:
    """A cooperative foreground test. Stop if focus, the input timestamp or a mouse target changes."""
    def __init__(self):
        self.cursor = gui.GetCursorPos()
        self.origin = self.cursor
        self.stamp = last_input()
        self.focus = None
        self.last_pid = None

    def guard(self, *, focus=True):
        if last_input() != self.stamp or gui.GetCursorPos() != self.cursor:
            raise RuntimeError(f"Input changed. Test stopped (pointer moved={gui.GetCursorPos() != self.cursor}, "
                               f"last input {idle()} ms ago)")
        for key in (con.VK_SHIFT, con.VK_CONTROL, con.VK_MENU, con.VK_LWIN, con.VK_RWIN, con.VK_LBUTTON,
                    con.VK_RBUTTON, con.VK_MBUTTON, con.VK_ESCAPE):
            if win32api.GetAsyncKeyState(key) & 0x8000:
                raise RuntimeError("A key or button is down. Test stopped")
        if focus and self.focus:
            check_own(self.focus, self.last_pid)
            if gui.GetForegroundWindow() != self.focus:
                raise RuntimeError("Foreground changed. Test stopped")

    def select(self, app):
        self.guard()
        hwnd, pid = app.state["hwnd"], app.pid
        check_own(hwnd, pid)
        self.focus, self.last_pid = hwnd, pid
        if gui.GetForegroundWindow() != hwnd:
            # Windows may disallow programmatic activation. Use the empty margin of the
            # test application's client area, after checking ownership twice.
            self.guard(focus=False)
            check_own(hwnd, pid)
            if app.process.poll() is not None or gui.IsIconic(hwnd):
                raise RuntimeError("Test fixture closed or minimized")
            # An idle test host may have a maximized foreground window. Place just the
            # fixture at the front, then return it to the normal z-band before any input.
            flags = (con.SWP_NOMOVE | con.SWP_NOSIZE | con.SWP_NOACTIVATE |
                     con.SWP_NOOWNERZORDER | con.SWP_SHOWWINDOW)
            try:
                gui.SetWindowPos(hwnd, con.HWND_TOPMOST, 0, 0, 0, 0, flags)
                sleep(.12)
            finally:
                check_own(hwnd, pid)
                gui.SetWindowPos(hwnd, con.HWND_NOTOPMOST, 0, 0, 0, 0, flags)
            sleep(.12)
            self.guard(focus=False)
            check_own(hwnd, pid)
            point = gui.ClientToScreen(hwnd, (7, 8))
            try:
                self.check_point(point)
            except RuntimeError as exc:
                raise RuntimeError(f"Fixture margin obstructed: {app.name} visible={bool(gui.IsWindowVisible(hwnd))} "
                                   f"rect={gui.GetWindowRect(hwnd)} point={point}. No click issued.") from exc
            win32api.SetCursorPos(point)
            self.cursor, self.stamp = point, last_input()
            sleep(.12)
            self.guard(focus=False)
            self.check_point(point)
            win32api.mouse_event(con.MOUSEEVENTF_LEFTDOWN, 0, 0)
            try:
                sleep(.115)
            finally:
                win32api.mouse_event(con.MOUSEEVENTF_LEFTUP, 0, 0)
            self.stamp = last_input()
            sleep(.18)
        self.guard()

    def check_point(self, point):
        hit = gui.WindowFromPoint(point)
        check_own(hit, self.last_pid)
        if gui.GetAncestor(hit, con.GA_ROOT) != self.focus:
            raise RuntimeError("The fixture is covered. No click issued")

    def click(self, app, command, hold):
        self.guard()
        if self.focus != app.state["hwnd"] or self.last_pid != app.pid or app.process.poll() is not None:
            raise RuntimeError("Stale fixture target")
        point = (command["x"], command["y"])
        self.check_point(point)
        win32api.SetCursorPos(point)
        self.cursor, self.stamp = point, last_input()
        sleep(.13)
        self.guard()
        self.check_point(point)
        win32api.mouse_event(con.MOUSEEVENTF_LEFTDOWN, 0, 0)
        try:
            sleep(hold)
        finally:
            win32api.mouse_event(con.MOUSEEVENTF_LEFTUP, 0, 0)
        self.stamp = last_input()
        if gui.GetCursorPos() != self.cursor:
            raise RuntimeError("Pointer moved during gesture. Test stopped")

    def restore(self):
        try:
            self.guard()
        except (RuntimeError, gui.error):
            return
        if self.focus and self.cursor != self.origin:
            win32api.SetCursorPos(self.origin)
            self.cursor, self.stamp = self.origin, last_input()


class Fixture:
    def __init__(self, name, process, folder):
        self.name, self.process, self.folder = name, process, folder
        self.pid = process.pid
        self.state = self.read(1)

    def read(self, idx):
        until = monotonic() + 12
        while monotonic() < until:
            if self.process.poll() is not None:
                error = self.folder / "failure.txt"
                raise RuntimeError(self.name + " closed " + (error.read_text() if error.is_file() else ""))
            try:
                row = (self.folder / "views.jsonl").read_text(encoding="utf-8-sig").splitlines()[idx-1]
                item = json.loads(row)
                if item["idx"] != idx:
                    raise RuntimeError("Unexpected fixture event")
                return item
            except (FileNotFoundError, PermissionError, IndexError, json.JSONDecodeError):
                sleep(.025)
        raise RuntimeError(f"Missing fixture event {self.name} {idx}")

    def step(self, desktop, action, spec, hold):
        cmd = next((c for c in self.state["commands"] if c["id"] == action), None)
        if not cmd:
            raise RuntimeError(f"{self.name} has no command {action} on {self.state['page']}")
        previous = self.state["page"]
        desktop.click(self, cmd, hold)
        rows = [self.read(self.state["idx"] + 1)]
        row = rows[-1]
        if row["via"] != action and not (row["via"] == "@back" and spec[previous].get("modal")):
            raise RuntimeError("Wrong fixture command")
        if row["via"] == "@back":
            row["via"] = action
        if spec[row["page"]].get("delay"):
            rows.append(self.read(row["idx"] + 1))
        self.state = rows[-1]
        desktop.focus = self.state["hwnd"]
        sleep(.065)
        desktop.guard()
        return rows


def prepare(root, name, config, index, generation):
    folder = root / f"{name}-{generation}"
    folder.mkdir()
    x, y = 65 + (index % 2) * 485, 65 + (index // 2) * 445
    (folder / "spec.json").write_text(json.dumps(dict(name="Sample "+name, pages=config, x=x, y=y)), encoding="utf-8")
    return folder


@contextmanager
def launch(root, name, config, index, *, generation=1):
    folder = prepare(root, name, config, index, generation)
    proc = subprocess.Popen([str(root / (name+".exe")), str(folder)], cwd=root)
    try:
        yield Fixture(name, proc, folder)
    finally:
        if proc.poll() is None:
            proc.terminate()
        proc.wait(timeout=8)
