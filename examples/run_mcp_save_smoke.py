import argparse
import asyncio
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client


TEST_INPUT = "MCP 输入 儲存 Écran Файл"
OCR_SAMPLES = {"zh-CN": "保存文件", "zh-TW": "儲存檔案", "en": "Save file",
               "ru": "Сохранить файл", "fr": "Préférences"}


def fixture(folder, visual=False):
    import os
    import tkinter as tk
    from tkinter import filedialog

    import win32gui

    root = tk.Tk()
    root.title("Desktop MCP save test")
    root.geometry(f"430x{450 if visual else 220}+100+100")
    root.update()
    hwnd = win32gui.GetAncestor(root.winfo_id(), 2)
    def save():
        path = filedialog.asksaveasfilename(
            parent=root, title="Desktop MCP Save As", initialdir=str(folder), initialfile="draft.txt"
        )
        if path and Path(path) == folder / "fixture.txt":
            Path(path).write_text("Desktop MCP save verification")
        root.destroy()

    if visual:
        canvas = tk.Canvas(root, background="white", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        canvas.create_rectangle(35, 42, 300, 132, fill="white", outline="black", tags="export")
        canvas.create_text(167, 87, text="EXPORT REPORT", fill="black",
                           font=("Segoe UI", 23), tags="export")
        canvas.create_rectangle(35, 145, 300, 185, fill="white", outline="black", tags="input")
        value = canvas.create_text(50, 165, anchor="w", text="", tags="input")
        sample_items = {}
        for index, (language, text) in enumerate(OCR_SAMPLES.items()):
            family = "Microsoft YaHei UI" if language.startswith("zh") else "Arial"
            sample_items[language] = canvas.create_text(30, 220 + 45 * index, text=text,
                                                        anchor="w", font=(family, 22), fill="black")

        def record_key(event):
            if event.char and event.char.isprintable():
                updated = canvas.itemcget(value, "text") + event.char
                canvas.itemconfigure(value, text=updated)
                (folder / "typed.txt").write_text(updated, encoding="utf-8")

        canvas.tag_bind("input", "<Button-1>", lambda _: canvas.focus_set())
        canvas.bind("<KeyPress>", record_key)
        canvas.tag_bind("export", "<Button-1>", lambda _: root.after_idle(save))
        root.update()
        root.lift()
        root.focus_force()
        root.update()
        if win32gui.GetForegroundWindow() != hwnd:
            import ctypes
            ctypes.windll.user32.SwitchToThisWindow(ctypes.c_void_p(hwnd), True)
        from win32gui import ClientToScreen, GetWindowRect
        sx, sy = ClientToScreen(canvas.winfo_id(), (0, 0))
        wx, wy = GetWindowRect(hwnd)[:2]
        regions = {}
        for language, item in sample_items.items():
            left, top, right, bottom = canvas.bbox(item)
            regions[language] = [sx - wx + left - 9, sy - wy + top - 5,
                                 sx - wx + right + 9, sy - wy + bottom + 5]
        (folder / "regions.json").write_text(json.dumps(regions), encoding="utf-8")
    (folder / "owner.json").write_text(json.dumps({"hwnd": hwnd, "pid": os.getpid()}))
    if not visual:
        root.after_idle(save)
    root.mainloop()


def json_bytes(payload):
    return len(json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


def dialog_button(view, command_id, captions):
    import win32gui
    for element in view.get("elements", []):
        if "invoke" not in element["actions"]:
            continue
        provider, _, native_id = element["id"].partition(":")
        if provider == "win32" and native_id.isdecimal():
            hwnd = int(native_id)
            if win32gui.IsWindow(hwnd) and win32gui.GetDlgCtrlID(hwnd) == command_id:
                return element
        if element["text"].replace("&", "").lower() in captions:
            return element
    return None


def overwrite_button(view):
    import win32con
    return dialog_button(view, win32con.IDYES, {"yes", "是", "是(y)", "да", "oui"})


async def smoke(visual=False, url=None, exe=None):
    with TemporaryDirectory() as directory:
        folder = Path(directory)
        output = folder / "fixture.txt"
        output.write_text("Original fixture content")
        command = [sys.executable, "-m", "examples.run_mcp_save_smoke", "--fixture", directory]
        if visual:
            command.append("--visual")
        child = subprocess.Popen(
            command,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        owner = None
        try:
            owner_file = folder / "owner.json"
            for _ in range(100):
                if owner_file.exists():
                    break
                if child.poll() is not None:
                    raise RuntimeError(f"fixture exited with {child.returncode}")
                await asyncio.sleep(0.05)
            owner = json.loads(owner_file.read_text())
            # Windows virtual environment launchers can create an interpreter child.
            import win32process
            assert win32process.GetWindowThreadProcessId(owner["hwnd"])[1] == owner["pid"]
            if exe:
                params = StdioServerParameters(command=str(Path(exe).resolve()), args=["--mcp"])
            else:
                params = StdioServerParameters(command=sys.executable, args=["-m", "desktop_core.mcp_server"])
            transport = streamable_http_client(url) if url else stdio_client(params)
            async with transport as streams:
                read, write = streams[:2]
                async with ClientSession(read, write, read_timeout_seconds=timedelta(seconds=60)) as client:
                    await client.initialize()

                    async def call(name, **arguments):
                        print(f"MCP {name}", flush=True)
                        result = await client.call_tool(name, arguments)
                        assert not result.isError, result
                        return result.structuredContent

                    absent = await call("inspect_output_file", path=str(folder / "absent.txt"))
                    assert absent["status"] == "missing", absent
                    original = await call("inspect_output_file", path=str(output), include_sha256=True)
                    assert original["sha256"] == sha256(b"Original fixture content").hexdigest()
                    if visual:
                        desktop = await call("desktop_overview", pid=owner["pid"])
                        if desktop["foreground_hwnd"] != owner["hwnd"]:
                            for _ in range(3):
                                desktop = await call("wait_for_foreground_change",
                                                     foreground_hwnd=desktop["foreground_hwnd"],
                                                     pid=owner["pid"], timeout_ms=10000, include_controls=False)
                                if desktop["foreground_hwnd"] == owner["hwnd"]:
                                    break
                            else:
                                raise RuntimeError("fixture did not acquire foreground")
                        input_params = {**owner, "rect": [25, 171, 320, 208], "mode": "image"}
                        frame = await client.call_tool("capture_region", input_params)
                        assert not frame.isError, frame
                        captured = json.loads(frame.content[0].text)
                        focus_click = await call("click_at", snapshot_id=captured["snapshot_id"], x=60, y=22)
                        assert focus_click["status"] == "dispatched", focus_click
                        frame = await client.call_tool("capture_region", input_params)
                        assert not frame.isError, frame
                        captured = json.loads(frame.content[0].text)
                        typed = await call("type_at_focus", snapshot_id=captured["snapshot_id"], text=TEST_INPUT)
                        assert typed["status"] == "dispatched", typed
                        for _ in range(40):
                            marker = folder / "typed.txt"
                            if marker.exists() and marker.read_text(encoding="utf-8") == TEST_INPUT:
                                break
                            await asyncio.sleep(0.05)
                        else:
                            actual = marker.read_text(encoding="utf-8") if marker.exists() else ""
                            raise RuntimeError(f"fixture keyboard readback mismatch: {ascii(actual)}")
                        regions = json.loads((folder / "regions.json").read_text(encoding="utf-8"))
                        for language, text in OCR_SAMPLES.items():
                            args = dict(**owner, rect=regions[language], mode="ocr", language=language)
                            reading = await client.call_tool("capture_region", args)
                            assert not reading.isError, reading
                            result = json.loads(reading.content[0].text)
                            recognized = "".join(w["text"] for w in result["words"]).replace(" ", "")
                            assert recognized == text.replace(" ", ""), (language, ascii(recognized))
                            assert result["ocr_language"] == language
                            print(f"Offline OCR {language}: matched", flush=True)
                        different_language = await client.call_tool("capture_region", {**args, "language": "ru"})
                        assert not different_language.isError, different_language
                        assert not json.loads(different_language.content[0].text)["ocr_reused"]
                        params = {**owner, "rect": [10, 35, 370, 173], "mode": "ocr", "language": "en"}
                        print("MCP capture_region (OCR)", flush=True)
                        frame = await client.call_tool("capture_region", params)
                        assert not frame.isError, frame
                        captured = json.loads(frame.content[0].text)
                        word = next(word for word in captured["words"] if word["text"] == "EXPORT REPORT")
                        print("MCP capture_region (OCR cache)", flush=True)
                        repeat = await client.call_tool("capture_region", params)
                        assert not repeat.isError, repeat
                        captured = json.loads(repeat.content[0].text)
                        assert captured["ocr_reused"]
                        left, top, right, bottom = word["box"]
                        clicked = await call("click_at", snapshot_id=captured["snapshot_id"],
                                             x=round((left+right)/2), y=round((top+bottom)/2))
                        assert clicked["status"] == "dispatched", clicked
                        replay = await call("click_at", snapshot_id=captured["snapshot_id"],
                                            x=round((left+right)/2), y=round((top+bottom)/2))
                        assert replay["status"] == "blocked", replay
                    modal = ({"status": "matched", "window": clicked["owned_modal"]}
                             if visual and clicked.get("owned_modal") else
                             await call("wait_for_owned_window", owner_hwnd=owner["hwnd"], pid=owner["pid"]))
                    if visual and clicked.get("owned_modal"):
                        print("Save As window arrived in the Export click result.", flush=True)
                    assert modal["status"] == "matched", modal
                    assert modal["window"]["title"] == "Desktop MCP Save As"
                    view = await call("inspect_window", hwnd=modal["window"]["hwnd"], pid=owner["pid"],
                                      provider="win32", actionable_only=True)
                    resync = await call("inspect_window", hwnd=modal["window"]["hwnd"], pid=owner["pid"],
                                        provider="win32", actionable_only=True, since_version="missing")
                    assert resync["mode"] == "baseline" and resync["elements"] == view["elements"]
                    unchanged = await call("inspect_window", hwnd=modal["window"]["hwnd"], pid=owner["pid"],
                                           provider="win32", actionable_only=True, since_version=view["version"])
                    assert unchanged["mode"] == "delta"
                    print(f"Control page UTF-8 bytes: baseline={json_bytes(view)}, "
                          f"unchanged_delta={json_bytes(unchanged)}", flush=True)
                    assert not (unchanged["upserted"] or unchanged["removed_ids"] or unchanged["metadata_changes"])
                    quiet = await call("wait_for_control_change", since_version=view["version"], timeout_ms=250)
                    assert quiet["status"] == "timeout" and quiet["view"]["upserted"] == []
                    missing = await call("wait_for_control_change", since_version="missing")
                    assert missing["status"] == "resync_required"
                    edit = next(e for e in view["elements"]
                                if e["text"] == "draft.txt" and "set_text" in e["actions"])
                    action = await call("act", observation_id=view["observation_id"],
                                        element_id=edit["id"], kind="set_text", value=output.name,
                                        since_version=view["version"])
                    assert action["status"] == "dispatched", action
                    assert action["text_readback"]["matches_requested"], action
                    delta = action["window_observation"]
                    assert delta["mode"] == "delta" and delta["base_version"] == view["version"]
                    assert [(item["id"], item["text"]) for item in delta["upserted"]] == [(edit["id"], output.name)]
                    assert delta["removed_ids"] == []
                    print(f"Filename update UTF-8 bytes: delta={json_bytes(delta)}", flush=True)
                    changed = await call("wait_for_control_change", since_version=view["version"], timeout_ms=1000)
                    assert changed["status"] == "changed"
                    assert changed["view"]["upserted"] == delta["upserted"]
                    import win32con
                    save = dialog_button(view, win32con.IDOK,
                                         {"save", "保存", "保存(s)", "儲存", "儲存(s)", "сохранить", "enregistrer"})
                    assert save is not None, "Save button unavailable"
                    action = await call("act", observation_id=delta["observation_id"],
                                        element_id=save["id"], kind="invoke")
                    assert action["status"] == "dispatched", action
                    assert output.read_text() == "Original fixture content"
                    modal_view = action.get("owned_modal_observation") or action.get("foreground_observation")
                    approve = overwrite_button(modal_view or {})
                    if approve is not None:
                        view = modal_view
                        print("Overwrite controls arrived in the Save result.", flush=True)
                    else:
                        # A dialog's handle can appear before its buttons exist.
                        # Look again inside the fixture process until the button is ready.
                        deadline = asyncio.get_running_loop().time() + 10
                        while asyncio.get_running_loop().time() < deadline:
                            desktop = await call("desktop_overview", pid=owner["pid"])
                            windows = [window for window in desktop["windows"]
                                       if window["hwnd"] not in (owner["hwnd"], modal["window"]["hwnd"])
                                       and window["enabled"] and window["class_name"] == "#32770"]
                            for window in windows:
                                observed = await client.call_tool(
                                    "inspect_window", dict(hwnd=window["hwnd"], pid=owner["pid"],
                                                           provider="win32", actionable_only=True)
                                )
                                if not observed.isError:
                                    view = observed.structuredContent
                                    approve = overwrite_button(view)
                                    if approve is not None:
                                        break
                            if approve is not None:
                                break
                            await asyncio.sleep(0.15)
                        else:
                            raise RuntimeError("overwrite confirmation control unavailable")
                    action = await call("act", observation_id=view["observation_id"],
                                        element_id=approve["id"], kind="invoke")
                    assert action["status"] == "dispatched", action
                    expected = sha256(b"Desktop MCP save verification").hexdigest()
                    proof = await call("wait_for_output_file", path=str(output), expected_sha256=expected)
                    assert proof["status"] == "matched", proof
                    assert proof["evidence"]["sha256"] != original["sha256"]
                    assert output.read_text() == "Desktop MCP save verification"
                    print("Filename updated, native overwrite confirmation handled, file contents verified.")
        finally:
            if child.poll() is None and owner is not None:
                import win32con
                import win32gui
                import win32process

                hwnd = owner["hwnd"]
                if win32gui.IsWindow(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == owner["pid"]:
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
                try:
                    child.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=5)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--visual", action="store_true")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--url", help="Test an already-running Streamable HTTP server")
    transport.add_argument("--exe", type=Path, help="Run the packaged server over stdio")
    options = parser.parse_args()
    if options.fixture:
        fixture(options.fixture, visual=options.visual)
    else:
        asyncio.run(smoke(visual=options.visual, url=options.url, exe=options.exe))
