"""Exercise the read-only MCP endpoint with owned, synthetic Windows fixtures."""
import argparse
import asyncio
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
import win32api
import win32con
import win32gui
import win32process


NATIVE_TEXT = "\r\n".join(f"Paragraph {n:02d} · 合成文本 · Français · Русский" for n in range(36))
ACTIONS = {"act", "click_at", "type_at_focus"}


def fixture(folder):
    rich_library = ctypes.WinDLL("Msftedit.dll")
    cls = win32gui.WNDCLASS()
    cls.hInstance = win32api.GetModuleHandle(None)
    cls.lpszClassName = "DesktopDeltaRichFixture"
    def procedure(hwnd, msg, wparam, lparam):
        if msg == win32con.WM_DESTROY:
            win32gui.PostQuitMessage(0)
            return 0
        return win32gui.DefWindowProc(hwnd, msg, wparam, lparam)
    cls.lpfnWndProc = procedure
    win32gui.RegisterClass(cls)
    root = win32gui.CreateWindowEx(0, cls.lpszClassName, "MCP synthetic RichEdit", win32con.WS_OVERLAPPEDWINDOW,
                                   90, 90, 450, 300, 0, 0, cls.hInstance, None)
    style = win32con.WS_CHILD | win32con.WS_VISIBLE | win32con.ES_MULTILINE | win32con.ES_READONLY
    edit = win32gui.CreateWindowEx(0, "RICHEDIT50W", "", style, 10, 10, 410, 230, root, 101, cls.hInstance, None)
    win32gui.SetWindowText(edit, NATIVE_TEXT)
    win32gui.ShowWindow(root, win32con.SW_SHOWNOACTIVATE)
    marker = folder / "ready.tmp"
    marker.write_text(json.dumps({"hwnd": root, "pid": os.getpid(), "edit": edit}), encoding="ascii")
    marker.replace(folder / "ready.json")
    win32gui.PumpMessages()
    del rich_library


async def call(client, tool, **args):
    result = await client.call_tool(tool, args)
    if result.isError:
        raise RuntimeError(f"{tool}: {result.content[0].text}")
    return result.structuredContent


async def full_text(client, observation_id, element_id, limit=177):
    args = {"observation_id": observation_id, "element_id": element_id, "limit": limit}
    chunks = []
    while True:
        value = await call(client, "read_element_text", **args)
        if value["status"] != "observed":
            return "", value.get("reason", value["status"])
        chunks.append(value["text"])
        if value["next_offset"] is None:
            return "".join(chunks), value["source"]
        args.update(offset=value["next_offset"], text_id=value["text_id"])


def close_owned_window(hwnd, pid):
    if hwnd and win32gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)


async def rich_example(client, folder):
    proc = subprocess.Popen([sys.executable, "-m", "examples.run_mcp_read_smoke", "--fixture", str(folder)],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    owner = {}
    try:
        for _ in range(120):
            if (folder / "ready.json").exists():
                break
            if proc.poll() is not None:
                raise RuntimeError("RichEdit fixture exited at startup")
            await asyncio.sleep(.05)
        owner = json.loads((folder / "ready.json").read_text(encoding="ascii"))
        target = {"hwnd": owner["hwnd"], "pid": owner["pid"]}
        view = await call(client, "inspect_window", **target, limit=1)
        ref = view["observation_id"]
        for role in ("Document", "Edit", "Pane"):
            matches = await call(client, "find_controls", observation_id=ref, role=role)
            for item in matches["elements"]:
                text, source = await full_text(client, ref, item["id"])
                normalized = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
                if normalized == NATIVE_TEXT.replace("\r\n", "\n") and source in {"uia_text_pattern", "native_rich_edit"}:
                    print(f"RichEdit: {len(normalized)} characters verified across pages via {source}.", flush=True)
                    return
        raise AssertionError("Native RichEdit text did not match the fixture")
    finally:
        if owner:
            close_owned_window(owner["hwnd"], owner["pid"])
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=5)


async def web_example(client, browser, folder):
    title = "Desktop Delta web fixture " + uuid4().hex[:10]
    page = folder / "fixture.html"
    page.write_text(f'<!doctype html><html><head><meta charset="utf-8"><title>{title}</title></head>'
                    '<body><main><h1>Quarterly sample</h1><p>Reading marker 4172</p>'
                    '<button type="button">Synthetic review</button></main></body></html>', encoding="utf-8")
    proc = subprocess.Popen([str(browser.resolve()), "--user-data-dir=" + str(folder / "browser-profile"),
                             "--no-first-run", "--no-default-browser-check", "--disable-background-networking",
                             "--force-renderer-accessibility", "--app=" + page.as_uri()],
                            creationflags=subprocess.CREATE_NO_WINDOW)
    hwnd = 0
    try:
        for _ in range(100):
            candidates = []
            def visit(h, _):
                if (win32gui.GetClassName(h) == "Chrome_WidgetWin_1" and title in win32gui.GetWindowText(h)
                        and win32process.GetWindowThreadProcessId(h)[1] == proc.pid):
                    candidates.append(h)
                return True
            win32gui.EnumWindows(visit, None)
            if len(candidates) == 1:
                hwnd = candidates[0]
                break
            if proc.poll() is not None:
                raise RuntimeError("Isolated browser exited at startup")
            await asyncio.sleep(.15)
        if not hwnd:
            raise RuntimeError("Isolated browser fixture window unavailable")
        for _ in range(8):
            view = await call(client, "inspect_window", hwnd=hwnd, pid=proc.pid, limit=1)
            ref = view["observation_id"]
            match = await call(client, "find_controls", observation_id=ref, role="Button",
                               query="Synthetic review", exact=True)
            docs = await call(client, "find_controls", observation_id=ref, role="Document")
            if match["matching_count"] and docs["matching_count"]:
                for item in docs["elements"]:
                    text, source = await full_text(client, ref, item["id"])
                    if "Reading marker 4172" in text:
                        print(f"H5: cached button search and document text verified via {source}.", flush=True)
                        return
            await asyncio.sleep(.35)
        raise AssertionError("The synthetic web page was not exposed by the browser")
    finally:
        close_owned_window(hwnd, proc.pid)
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(timeout=5)


async def smoke(url, browser):
    transport = (streamable_http_client(url) if url else
                 stdio_client(StdioServerParameters(command=sys.executable,
                               args=["-m", "desktop_core.mcp_server", "--read-only"])))
    with TemporaryDirectory(ignore_cleanup_errors=True) as path:
        async with transport as streams:
            async with ClientSession(*streams[:2]) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                names = {tool.name for tool in tools}
                assert not names & ACTIONS and {"find_controls", "read_element_text", "read_export"} <= names
                assert all(tool.annotations and tool.annotations.readOnlyHint is True for tool in tools)
                for name in ACTIONS:
                    response = await client.call_tool(name, {})
                    assert response.isError and "unknown tool" in response.content[0].text.lower(), response.content
                print(f"{len(tools)} read tools. All three direct action calls were rejected.", flush=True)
                await rich_example(client, Path(path))
                if browser:
                    await web_example(client, browser, Path(path))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", help="Read-only Streamable HTTP endpoint; defaults to read-only source stdio")
    parser.add_argument("--browser", type=Path, help="Optional Edge or Chrome executable for an isolated H5 fixture")
    parser.add_argument("--fixture", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fixture:
        fixture(args.fixture)
    else:
        asyncio.run(smoke(args.url, args.browser))
