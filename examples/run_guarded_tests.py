"""Run the Windows suite with a temporary profile. Tk integration uses --private-gui or --gui."""

import argparse
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4


GUARDED = (
    "win32api.SetCursorPos", "win32api.mouse_event", "win32api.keybd_event",
    "win32gui.SetForegroundWindow", "win32gui.PostMessage", "win32gui.EnumWindows", "win32gui.GetForegroundWindow",
    "desktop_core.windows.WindowsBackend.__init__", "PIL.ImageGrab.grab",
)


def run_suite(gui):
    root = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(prefix="Delta-Unit-") as folder, ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {
            "LOCALAPPDATA": folder, "DELTA_TEST_GUI": "1" if gui else "0",
        }))
        for name in (*GUARDED, *(() if gui else ("tkinter.Tk",))):
            stack.enter_context(patch(name, side_effect=AssertionError("Unexpected desktop access via " + name)))
        if gui:
            for method in ("clipboard_clear", "clipboard_append", "clipboard_get"):
                stack.enter_context(patch("tkinter.Misc." + method, side_effect=AssertionError("Shared clipboard")))
        # Fake providers remain deterministic on headless Windows CI.
        stack.enter_context(patch("desktop_core.mcp_server._station_visible", return_value=True))
        suite = unittest.defaultTestLoader.discover(str(root / "tests"))
        result = unittest.TextTestRunner().run(suite)
        print(f"Ran {result.testsRun - len(result.skipped)} tests with {len(result.skipped)} skipped.")
        return int(not result.wasSuccessful())


def private_suite():
    """Start the GUI suite on a newly created desktop. Never activate it or fall back to the live one."""
    import win32con as con
    import win32event
    import win32process
    import win32service
    from .run_learning_replay import child, desktop_name

    if name := os.environ.get("DELTA_UNIT_DESKTOP"):
        if not name.startswith("DeltaUnit_") or desktop_name() != name:
            raise RuntimeError("Private test desktop unavailable")
        with (Path(os.environ["TEMP"]) / "result.txt").open("x", encoding="utf-8") as log, \
                redirect_stdout(log), redirect_stderr(log):
            return run_suite(True)
    name = "DeltaUnit_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desktop = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="delta-unit-gui-") as profile:
            env = {**os.environ, "LOCALAPPDATA": profile, "TEMP": profile, "TMP": profile,
                   "DELTA_UNIT_DESKTOP": name, "PYTHONUTF8": "1"}
            command = [sys.executable, "-B", "-m", "examples.run_guarded_tests", "--private-gui"]
            with child(command, name, env) as (handle, _):
                if win32event.WaitForSingleObject(handle, 300000) != 0:
                    raise TimeoutError("GUI tests timed out")
                status = win32process.GetExitCodeProcess(handle)
            print((Path(profile) / "result.txt").read_text(encoding="utf-8"), end="")
            return status
    finally:
        desktop.CloseDesktop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--gui", action="store_true", help="Include native Tk tests on an idle test desktop")
    group.add_argument("--private-gui", action="store_true", help="Include native Tk on a separate inactive desktop")
    args = parser.parse_args()
    raise SystemExit(private_suite() if args.private_gui else run_suite(args.gui))


if __name__ == "__main__":
    main()
