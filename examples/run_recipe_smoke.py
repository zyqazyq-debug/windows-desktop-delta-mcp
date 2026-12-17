"""Verify, replay and reconcile a Save As recipe on owned Windows test fixtures."""

import argparse
import asyncio
import ctypes
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import win32con
import win32gui
import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from .run_page_map_smoke import click, compile_fixture, gui_recorder, launch, stdio_recorder, until


async def tool(client, name, **args):
    result = await client.call_tool(name, args)
    if result.isError:
        raise RuntimeError(result.content[0].text)
    return result.structuredContent


def count(folder, filename):
    path = folder / filename
    return len(path.read_text().splitlines()) if path.exists() else 0


async def check_readonly(client):
    names = {tool.name for tool in (await client.list_tools()).tools}
    assert len(names) == 15 and {"recipe_context", "read_recipes"} <= names, names
    assert not names.intersection({"act", "click_at", "type_at_focus", "verify_recipe", "run_recipe"}), names
    assert (await client.call_tool("run_recipe", {})).isError
    assert (await client.call_tool("verify_recipe", {})).isError


async def check_http_readonly(port):
    async with httpx.AsyncClient(trust_env=False) as http:
        async with streamable_http_client(f"http://127.0.0.1:{port}/read-only/mcp", http_client=http) as (
            r,
            w,
            _,
        ):
            async with ClientSession(r, w) as client:
                await client.initialize()
                await check_readonly(client)


async def powershell(port, request_id, *args):
    script = Path(__file__).with_name("Invoke-DesktopRecipe.ps1")
    result = await asyncio.to_thread(
        subprocess.run,
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(script),
            "-Port",
            str(port),
            "-RequestId",
            request_id,
            "-AsJson",
            *args,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=60,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace"))
    return json.loads(result.stdout)


async def author(client, instance, open_picker=None):
    pid, hwnd, point = instance
    home = await tool(client, "recipe_context", pid=pid, hwnd=hwnd)
    assert (
        sum(t["target"].get("name") == "Save As" and t["target"]["role"] == "Button" for t in home["targets"])
        == 1
    ), home
    if open_picker is None:
        await click(point, pid)
    else:
        open_picker(instance)
    modal = await tool(client, "wait_for_owned_window", owner_hwnd=hwnd, pid=pid, class_name="#32770")
    dialog = modal["window"]["hwnd"]
    try:
        scope = await tool(client, "recipe_context", hwnd=dialog, pid=pid, limit=150, provider="win32")
        fields = [t["target"] for t in scope["targets"] if "set_text" in t["actions"]]
        filename = [f for f in fields if f.get("automation_id") in {"1001", "1148"} and f["role"] == "Edit"]
        assert len(filename) == 1, fields
        assert any(t["target"].get("automation_id") == "1" for t in scope["targets"]), scope
    finally:
        win32gui.PostMessage(dialog, win32con.WM_CLOSE, 0, 0)

    async def closed():
        return not win32gui.IsWindow(dialog) and win32gui.IsWindowEnabled(hwnd)

    await until(closed, bool, "authoring dialog still open")
    page = scope["page_id"]
    return {
        "name": "Save a text file",
        "app_id": home["app_id"],
        "steps": [
            {
                "op": "invoke",
                "page_id": home["page_id"],
                "method": "foreground_click",
                "target": {"role": "Button", "name": "Save As"},
                "expect": {"kind": "owned_window", "page_id": page, "provider": "win32"},
            },
            {
                "op": "set_text",
                "page_id": page,
                "provider": "win32",
                "target": {"role": "Edit", "automation_id": filename[0]["automation_id"]},
                "value_param": "output",
            },
            {
                "op": "invoke",
                "page_id": page,
                "provider": "win32",
                "target": {"role": "Button", "automation_id": "1"},
                "expect": {"kind": "file_sha256", "path_param": "output", "sha256_param": "hash"},
            },
        ],
    }


async def run(exe, transport, output):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    expected = sha256(b"Verified desktop recipe").hexdigest()
    port = None
    recorder = stdio_recorder
    if transport == "http":
        with socket.socket() as reserve:
            reserve.bind(("127.0.0.1", 0))
            port = reserve.getsockname()[1]
        recorder = partial(gui_recorder, port=port)
    with TemporaryDirectory(prefix="delta-recipe-") as tmp:
        base = Path(tmp)
        if exe and transport == "http":
            exe = Path(shutil.copyfile(exe, base / "WindowsDesktopDelta.exe")).resolve()
        target, profile = base / "RecipeEditor.exe", base / "profile"
        compile_fixture(target)
        first, second, late = (base / name for name in ("one", "two", "three"))

        def params(folder):
            return {"output": str(folder / "TransientRecipeSample.txt"), "hash": expected}

        async with launch(target, first, "First", "recipe") as instance:
            async with recorder(exe, profile, instance, False, True) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert len(names) == 20 and {"verify_recipe", "run_recipe"} <= names, names
                if port:
                    await check_http_readonly(port)
                plan = await author(client, instance)
                args = dict(
                    hwnd=instance[1],
                    pid=instance[0],
                    request_id=str(uuid4()),
                    recipe=plan,
                    parameters=params(first),
                    timeout_ms=3000,
                )
                trial = await tool(client, "verify_recipe", **args)
                assert trial["status"] == "verified" and trial["steps_verified"] == 3, trial
                saved = trial["recipe_id"]
                assert sha256(Path(params(first)["output"]).read_bytes()).hexdigest() == expected
                repeated = await tool(client, "verify_recipe", **args)
                assert repeated["existing_request"] and count(first, "save-count") == 1, repeated
                conflict = await tool(
                    client, "verify_recipe", **{**args, "parameters": {**params(first), "hash": "0" * 64}}
                )
                assert conflict["status"] == "request_conflict", conflict
                print("Trial verified, duplicate and conflicting UUID checked", flush=True)
        async with launch(target, second, "Second", "recipe") as instance:
            async with recorder(exe, profile, instance, True, True) as client:
                book = await tool(client, "read_recipes", app_id=plan["app_id"])
                assert [r["recipe_id"] for r in book["recipes"]] == [saved], book
                args = dict(pid=instance[0], hwnd=instance[1], recipe_id=saved, parameters=params(second))
                request_id = str(uuid4())
                if port:
                    argfile = base / "arguments.json"
                    argfile.write_text(json.dumps(params(second)), encoding="utf-8")
                    replay = await powershell(
                        port,
                        request_id,
                        "-WindowHandle",
                        str(args["hwnd"]),
                        "-ProcessId",
                        str(args["pid"]),
                        "-RecipeId",
                        saved,
                        "-ParametersFile",
                        str(argfile),
                    )
                    assert (await powershell(port, request_id, "-Status"))["status"] == "verified", replay
                else:
                    replay = await tool(client, "run_recipe", request_id=request_id, **args)
                assert replay["status"] == "verified" and count(second, "save-count") == 1, replay
                already = await tool(client, "run_recipe", request_id=str(uuid4()), **args)
                assert already["status"] == "already_satisfied" and count(second, "open-count") == 1, already
                bad = {
                    **plan,
                    "name": "Ambiguous fixture action",
                    "steps": [{**plan["steps"][0], "target": {"role": "Button", "name": "Review"}}],
                }
                ambiguous = await tool(
                    client,
                    "verify_recipe",
                    hwnd=instance[1],
                    pid=instance[0],
                    request_id=str(uuid4()),
                    recipe=bad,
                    parameters={},
                )
                assert (
                    ambiguous.get("reason") == "ambiguous_control" and ambiguous.get("matching_count") == 2
                ), ambiguous
                assert (
                    count(second, "review-count") == 0
                    and len((await tool(client, "read_recipes"))["recipes"]) == 1
                )
                print("Restarted app and MCP, replay verified; ambiguous action never dispatched", flush=True)
        async with launch(target, late, "Third", "recipe-delay") as instance:
            args = dict(
                pid=instance[0],
                hwnd=instance[1],
                recipe_id=saved,
                parameters=params(late),
                request_id=str(uuid4()),
                timeout_ms=3000,
            )
            async with recorder(exe, profile, instance, True, True) as client:
                pending = await tool(client, "run_recipe", **args)
                assert pending.get("reason") == "file_result_unconfirmed" and pending["can_recheck_file"], (
                    pending
                )
                duplicate = await tool(client, "run_recipe", **args)
                assert duplicate["existing_request"] and duplicate["status"] == "needs_review", duplicate
                assert count(late, "save-count") == 1 and not Path(params(late)["output"]).exists()
            (late / "finish-save").touch()

            async def written():
                return Path(params(late)["output"]).is_file()

            await until(written, bool, "deferred Windows save did not finish")
            async with recorder(exe, profile, instance, True, True) as client:
                reconciled = await tool(client, "run_recipe", **args)
                assert (
                    reconciled["status"] == "verified"
                    and reconciled["reconciled"]
                    and reconciled["existing_request"]
                ), reconciled
                assert count(late, "open-count") == 1 and count(late, "save-count") == 1
                assert (await tool(client, "read_recipes", request_id=args["request_id"]))[
                    "status"
                ] == "verified"
            if not port:
                async with stdio_recorder(exe, profile, instance, True) as client:
                    await check_readonly(client)
        db = sqlite3.connect(profile / "Windows Desktop Delta" / "recipes.sqlite3")
        try:
            dumped = "\n".join(db.iterdump())
        finally:
            db.close()
        assert not any(s in dumped for s in ("TransientRecipeSample", base.name, expected))
        report = {
            "transport": transport,
            "server": "exe" if exe else "source",
            "recipe_id": saved,
            "verified_steps": 3,
            "restarted_replay": True,
            "ambiguous_matches": 2,
            "ambiguous_clicks": 0,
            "deferred_save_dispatches": count(late, "save-count"),
            "reconciled_after_server_restart": True,
            "runtime_values_in_recipe_database": False,
            "model_calls": 0,
            "powershell_replay_and_status": bool(port),
            "readonly_tools": 15,
            "action_endpoint_tools": 20,
        }
        if exe:
            binary_hash = sha256()
            with exe.open("rb") as artifact:
                for block in iter(lambda: artifact.read(1024 * 1024), b""):
                    binary_hash.update(block)
            report["exe_sha256"] = binary_hash.hexdigest()
        if output:
            output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--transport", choices=("http", "stdio"), default="stdio")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.exe, args.transport, args.output))
