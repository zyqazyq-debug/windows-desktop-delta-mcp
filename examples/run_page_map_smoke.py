"""Exercise real menu and toolbar clicks across app and MCP restarts using a temporary profile."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import ctypes
from ctypes import wintypes
from datetime import timedelta
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import win32api
import win32con as w
import win32gui as g
import win32process
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


async def until(operation, predicate, description, seconds=16):
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    while True:
        value = await operation()
        if predicate(value):
            return value
        if loop.time() >= end:
            raise AssertionError(f"{description}: {value}")
        await asyncio.sleep(.12)


async def inspect_map(client, **args):
    response = await client.call_tool("read_page_map", {"limit": 100, **args})
    if response.isError:
        raise RuntimeError(response.content[0].text)
    return response.structuredContent


def owned_at(point, pid):
    hit = g.WindowFromPoint(point)
    return hit and win32process.GetWindowThreadProcessId(hit)[1] == pid


async def click(point, pid, *, hover_seconds=.24):
    if not owned_at(point, pid):
        raise RuntimeError("The test window is covered at the requested point")
    win32api.SetCursorPos(point)
    if hover_seconds:
        await asyncio.sleep(hover_seconds)
    at = g.GetCursorPos()
    if at != point or not owned_at(point, pid):
        raise RuntimeError(f"Test click not sent (requested {point}, actual {at}, owned={bool(owned_at(point,pid))})")
    win32api.mouse_event(w.MOUSEEVENTF_LEFTDOWN, 0, 0)
    try:
        await asyncio.sleep(.18)
    finally:
        win32api.mouse_event(w.MOUSEEVENTF_LEFTUP, 0, 0)


def menu_point_at(hwnd, menu, position):
    rect = wintypes.RECT()
    if ctypes.windll.user32.GetMenuItemRect(wintypes.HWND(hwnd), wintypes.HMENU(menu), position, ctypes.byref(rect)):
        return ((rect.left+rect.right)//2, (rect.top+rect.bottom)//2)


def last_popup(hwnd):
    get_popup = ctypes.windll.user32.GetLastActivePopup
    get_popup.restype = wintypes.HWND
    return get_popup(wintypes.HWND(hwnd))


async def activate_fixture(hwnd, pid):
    if not g.IsWindow(hwnd) or win32process.GetWindowThreadProcessId(hwnd)[1] != pid:
        raise RuntimeError("Test window no longer belongs to fixture")
    if g.GetForegroundWindow() == hwnd:
        return
    try:
        g.SetForegroundWindow(hwnd)
    except g.error:
        pass
    await asyncio.sleep(.15)
    if g.GetForegroundWindow() != hwnd:
        await click(g.ClientToScreen(hwnd, (270, 95)), pid, hover_seconds=0)
        async def focused():
            return g.GetForegroundWindow() == hwnd
        await until(focused, bool, "Fixture must be in the foreground", seconds=1.5)


@asynccontextmanager
async def launch(target, folder, sample, *options, activate=True):
    folder.mkdir()
    proc = subprocess.Popen([str(target), str(folder), sample, *options])
    hwnd = 0
    try:
        async def ready():
            if proc.poll() is not None:
                raise RuntimeError("Fixture exited")
            marker = folder/"ready"
            return marker.read_text() if marker.exists() else ""
        marker = await until(ready, bool, "fixture did not start")
        hwnd, toolbar, x, y = map(int, marker.split(","))
        if activate:
            await activate_fixture(hwnd, proc.pid)
        yield proc.pid, hwnd, (x, y)
    finally:
        if hwnd and g.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == proc.pid:
            popup = last_popup(hwnd)
            if popup and popup != hwnd:
                g.PostMessage(popup, w.WM_CLOSE, 0, 0)
            g.PostMessage(hwnd, w.WM_CLOSE, 0, 0)
        try:
            await asyncio.to_thread(proc.wait, 4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)


@asynccontextmanager
async def stdio_recorder(exe, profile, instance, resume, allow_actions=False):
    pid = instance[0]
    command, args = (str(exe.resolve()), ["--mcp"]) if exe else (sys.executable, ["-m","desktop_core.mcp_server"])
    params = StdioServerParameters(command=command, args=[*args,*([] if allow_actions else ["--read-only"]),"--map-pid",str(pid)],
                                   env={"LOCALAPPDATA": str(profile)})
    async with stdio_client(params) as (r, writer), ClientSession(r, writer, read_timeout_seconds=timedelta(seconds=30)) as client:
        await client.initialize()
        yield client


@asynccontextmanager
async def gui_recorder(exe, profile, instance, resume, allow_actions=False, port=None):
    import httpx
    pid, target_hwnd, _ = instance
    if port is None:
        with socket.socket() as port_socket:
            port_socket.bind(("127.0.0.1", 0))
            port = port_socket.getsockname()[1]
    # A Windows venv launcher can spawn another process that owns the actual Tk window.
    marker = profile.parent / f"launcher-{uuid4().hex}.pid"
    if exe:
        command = [str(exe)]
    else:
        command = [sys.executable, "-c",
                   "import os,runpy,sys; from pathlib import Path; "
                   "Path(sys.argv.pop(1)).write_text(str(os.getpid())); "
                   "runpy.run_module('desktop_core.gui',run_name='__main__')", str(marker)]
    if not resume:
        command += ["--map-pid", str(pid)]
    proc = subprocess.Popen([*command, "--allow-actions" if allow_actions else "--read-only", "--port", str(port)],
                            env={**os.environ, "LOCALAPPDATA": str(profile)}, creationflags=subprocess.CREATE_NO_WINDOW)
    def launcher_window():
        found = []
        recorded = marker.read_text() if not exe and marker.is_file() else ""
        launcher_pid = int(recorded) if recorded.isdecimal() else proc.pid
        def visit(hwnd, _):
            if g.GetWindowText(hwnd).startswith("Windows Desktop Delta · "):
                owner = win32process.GetWindowThreadProcessId(hwnd)[1]
                if owner == launcher_pid:
                    found.append(hwnd)
                elif exe is not None:
                    try:
                        handle = win32api.OpenProcess(0x1000, False, owner)
                    except OSError:
                        return True
                    try:
                        if Path(win32process.GetModuleFileNameEx(handle, 0)).resolve() == exe:
                            found.append(hwnd)
                    finally:
                        handle.Close()
            return True
        g.EnumWindows(visit, None)
        return found[0] if len(found) == 1 else None
    try:
        async def ready():
            if proc.poll() is not None:
                raise RuntimeError("Launcher exited before MCP became available")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.1):
                    return bool(launcher_window())
            except OSError:
                return False
        await until(ready, bool, "GUI listener did not start", seconds=30)
        # The launcher runs in the background during these tests. Minimize only
        # the launcher started by this context, then wait for our fixture to settle.
        window = launcher_window()
        if window:
            g.ShowWindow(window, w.SW_MINIMIZE)
        await asyncio.sleep(.25)
        await activate_fixture(target_hwnd, pid)
        async with httpx.AsyncClient(trust_env=False) as http:
            endpoint = "/mcp" if allow_actions else "/read-only/mcp"
            async with streamable_http_client(f"http://127.0.0.1:{port}{endpoint}", http_client=http) as (r,writer,_):
                async with ClientSession(r,writer,read_timeout_seconds=timedelta(seconds=30)) as client:
                    await client.initialize()
                    yield client
    finally:
        hwnd = launcher_window()
        if hwnd:
            g.PostMessage(hwnd, w.WM_CLOSE, 0, 0)
        try:
            await asyncio.to_thread(proc.wait, 10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)


async def home(client, pid):
    state = await until(lambda: inspect_map(client),
        lambda s: s["pid"] == pid and s["status"] == "recording" and any(not p["owned_window"] for p in s["pages"]),
        "main window not recorded")
    return state, next(p for p in state["pages"] if not p["owned_window"])


async def open_dialog(client, instance, route):
    pid, hwnd, toolbar_point = instance
    before, main = await home(client, pid)
    initial_visits = sum(p["visits"] for p in before["pages"] if p["owned_window"])
    if route == "menu":
        menu = g.GetMenu(hwnd)
        submenu = g.GetSubMenu(menu, 0)
        await click(menu_point_at(hwnd, menu, 0), pid)
        async def menu_point():
            try:
                p = menu_point_at(hwnd, submenu, 0)
                if p and owned_at(p, pid) and g.GetClassName(g.WindowFromPoint(p)) == "#32768":
                    return p
            except OSError:
                pass
        await click(await until(menu_point, bool, "native menu did not open"), pid)
    else:
        await click(toolbar_point, pid)
    async def dialog_handle():
        popup = last_popup(hwnd)
        if (popup and popup != hwnd and g.IsWindow(popup) and g.GetClassName(popup) == "#32770" and
                win32process.GetWindowThreadProcessId(popup)[1] == pid and g.GetWindow(popup, w.GW_OWNER) == hwnd):
            return popup
    dialog = await until(dialog_handle, bool, "native Save As did not open")
    try:
        state = await until(lambda: inspect_map(client),
            lambda s: sum(p["visits"] for p in s["pages"] if p["owned_window"]) > initial_visits, "dialog not recorded")
        dialogs = [p for p in state["pages"] if p["owned_window"]]
        assert len(dialogs) == 1, dialogs
        detail = await inspect_map(client, map_id=state["map_id"], page_id=dialogs[0]["page_id"])
        return main["page_id"], detail
    finally:
        g.PostMessage(dialog, w.WM_CLOSE, 0, 0)
        await until(lambda: inspect_map(client), lambda s: any(p["page_id"] == main["page_id"] and
                    p["visits"] > main["visits"] for p in s["pages"]), "main window not recorded again")


def compile_fixture(target):
    compiler = Path(os.environ["SystemRoot"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/out:"+str(target), "/r:System.Windows.Forms.dll",
                    "/r:System.Drawing.dll", str(Path(__file__).with_name("PageMapFixture.cs"))], check=True)


async def run(exe, output, transport):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    with TemporaryDirectory(prefix="delta-map-") as temp:
        base = Path(temp)
        target, profile = base/"Editor.exe", base/"profile"
        if exe is not None and transport == "http":
            # Unique image path lets cleanup identify only this launcher's frozen child process.
            exe = Path(shutil.copyfile(exe, base/"WindowsDesktopDelta.exe")).resolve()
        recorder = gui_recorder if transport == "http" else stdio_recorder
        compile_fixture(target)
        async with launch(target, base/"first", "MapSampleAlpha") as first:
            async with recorder(exe, profile, first, resume=False) as client:
                root, first_read = await open_dialog(client, first, "menu")
                assert first_read["page"]["visits"] == 1, first_read["page"]
                assert any(e["evidence"] == "menu_observed" and e["from"] == root for e in first_read["incoming"]), first_read["incoming"]
                print("Menu route", first_read["incoming"], flush=True)
        # Both the app and server have exited. Only the on-disk map crosses this boundary.
        async with launch(target, base/"second", "MapSampleBravo") as second:
            async with recorder(exe, profile, second, resume=True) as client:
                restored, _ = await home(client, second[0])
                assert restored["restored_pages"] == 2 and restored["app_id"] == first_read["app_id"], restored
                root2, second_read = await open_dialog(client, second, "toolbar")
                assert root2 == root and second_read["page"]["page_id"] == first_read["page"]["page_id"]
                incoming = [e for e in second_read["incoming"] if e["from"] == root]
                print("Restored routes", incoming, flush=True)
                assert len(incoming) == 2 and second_read["page"]["visits"] == 2, second_read
                assert any(e["via"] and e["via"].get("container") == "ToolBar" for e in incoming), incoming
                # Keep this same MCP process alive through another target exit and new PID.
                g.PostMessage(second[1], w.WM_CLOSE, 0, 0)
                await until(lambda: inspect_map(client), lambda s: s["status"] == "waiting", "waiting for relaunch")
                async with launch(target, base/"third", "MapSampleCharlie") as third:
                    continued, _ = await home(client, third[0])
                    assert continued["app_id"] == restored["app_id"] and continued["map_id"] == restored["map_id"]
                    assert continued["page_count"] == 2
        databases = list((profile/"Windows Desktop Delta"/"maps").glob("*.sqlite3"))
        assert len(databases) == 1
        with sqlite3.connect(databases[0]) as db:
            stored = "\n".join(db.iterdump())
        db.close()
        assert all(s not in stored for s in ("MapSample", base.name, target.name)), "Test filename or local path entered the map"
        report = {"transport": transport, "build": "exe" if exe else "source", "target": "WinForms with native Save As",
                  "fixture_pids": [first[0], second[0], third[0]], "mcp_sessions": 2, "restored_pages": restored["restored_pages"],
                  "pages": continued["page_count"], "dialog_id": second_read["page"]["page_id"],
                  "dialog_visits": second_read["page"]["visits"], "incoming": incoming, "automatic_reattach": True,
                  "sample_filenames_in_storage": False, "model_calls": 0}
        if output:
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, help="Test a frozen MCP server instead of the checkout")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--transport", choices=["stdio", "http"], default="stdio",
                        help="HTTP also restarts the GUI without a PID to check automatic resumption")
    args = parser.parse_args()
    asyncio.run(run(args.exe, args.output, args.transport))
