"""Learn and replay read-only order-detail navigation on a synthetic Windows list, without a file dialog."""

import argparse
import asyncio
from contextlib import closing
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from uuid import uuid4

import win32con
import win32gui

from .run_page_map_smoke import click, inspect_map, launch, menu_point_at, owned_at, stdio_recorder, until
from .run_recipe_smoke import tool


def compile_details(target):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run(
        [
            str(compiler),
            "/nologo",
            "/target:winexe",
            "/out:" + str(target),
            "/r:System.Windows.Forms.dll",
            "/r:System.Drawing.dll",
            str(Path(__file__).with_name("DetailsFixture.cs")),
        ],
        check=True,
    )


async def read_detail(client, instance, expected):
    pid, hwnd, _ = instance

    async def owned_detail():
        state = await tool(client, "desktop_overview", pid=pid)
        found = [
            w
            for w in state["windows"]
            if w["owner"] == hwnd and w["pid"] == pid and w["enabled"] and w["title"] == "Order details"
        ]
        assert len(found) <= 1, found
        return found[0]["hwnd"] if found else None

    child = await until(owned_detail, bool, "fixture's detail dialog did not open")
    try:
        view = await tool(client, "inspect_window", pid=pid, hwnd=child)
        matches = await tool(client, "find_controls", observation_id=view["observation_id"], role="Edit")
        assert matches["matching_count"] == 1, matches
        number = await tool(
            client,
            "read_element_text",
            observation_id=view["observation_id"],
            element_id=matches["elements"][0]["id"],
        )
        assert number["status"] == "observed" and number["text"] == expected, number
        return child, number["text"]
    except BaseException:
        if win32gui.IsWindow(child):
            win32gui.PostMessage(child, win32con.WM_CLOSE, 0, 0)
        raise


async def close_detail(child):
    win32gui.PostMessage(child, win32con.WM_CLOSE, 0, 0)

    async def closed():
        return not win32gui.IsWindow(child)

    await until(closed, bool, "detail window remained open")


async def teach(client, instance, route, expected):
    pid, hwnd, point = instance
    home = await tool(client, "recipe_context", pid=pid, hwnd=hwnd)
    src = home["page_id"]
    before = await until(
        lambda: inspect_map(client),
        lambda s: s["pid"] == pid and any(p["page_id"] == src for p in s["pages"]),
        "source layout not recorded",
    )
    visits = next(p["visits"] for p in before["pages"] if p["page_id"] == src)
    if route == "toolbar":
        await click(point, pid)
    else:
        bar = win32gui.GetMenu(hwnd)
        menu = win32gui.GetSubMenu(bar, 0)
        await click(menu_point_at(hwnd, bar, 0), pid)

        async def item():
            p = menu_point_at(hwnd, menu, 0)
            if p and owned_at(p, pid) and win32gui.GetClassName(win32gui.WindowFromPoint(p)) == "#32768":
                return p

        await click(await until(item, bool, "order menu did not open"), pid)
    child, _ = await read_detail(client, instance, expected)
    try:
        dest = (await tool(client, "recipe_context", pid=pid, hwnd=child))["page_id"]

        async def edge():
            state = await inspect_map(client, map_id=before["map_id"], page_id=dest)
            for entry in state.get("incoming", []):
                via = entry.get("via") or {}
                signal = {"menu_observed"} if route == "menu" else {"invoke_observed", "pointer_observed"}
                if (
                    entry["from"] == src
                    and via.get("name") == "Details"
                    and via.get("container") == ("MenuBar" if route == "menu" else "ToolBar")
                    and signal.intersection(entry["signals"])
                ):
                    return entry

        await until(edge, bool, f"missing {route} evidence for Details")
    finally:
        await close_detail(child)
    await until(
        lambda: inspect_map(client),
        lambda s: any(p["page_id"] == src and p["visits"] > visits for p in s["pages"]),
        "recorder did not return to list",
    )
    return home["app_id"], src, dest


async def execute(client, instance, mode, plan_or_id, expected, kind, source):
    key = "recipe" if mode == "verify_recipe" else "recipe_id"
    receipt = await tool(
        client,
        mode,
        **{key: plan_or_id},
        pid=instance[0],
        hwnd=instance[1],
        parameters={},
        request_id=str(uuid4()),
        timeout_ms=4500,
    )
    assert receipt["status"] == "verified", receipt
    choices = [(r["page_id"], r["kind"]) for r in receipt["route_choices"]]
    assert choices == [(source, kind)], receipt
    child, actual = await read_detail(client, instance, expected)
    await close_detail(child)
    return receipt["recipe_id"], actual


async def run(exe, output):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    with TemporaryDirectory(prefix="delta-order-details-") as root:
        base = Path(root)
        fixture, profile = base / "OrderBrowser.exe", base / "profile"
        compile_details(fixture)
        samples = ["SYNTHETIC-DEMO-A", "SYNTHETIC-DEMO-B", "SYNTHETIC-TRIAL-C", "SYNTHETIC-RUN-D"]
        async with launch(fixture, base / "show", samples[0]) as instance:
            async with stdio_recorder(exe, profile, instance, False, True) as client:
                app, normal, dest = await teach(client, instance, "toolbar", samples[0] + "-01")
                assert await teach(client, instance, "menu", samples[0] + "-01") == (app, normal, dest)
        async with launch(fixture, base / "hide", samples[1], "hidden") as instance:
            async with stdio_recorder(exe, profile, instance, True, True) as client:
                same, hidden, detail = await teach(client, instance, "menu", samples[1] + "-01")
                assert same == app and hidden != normal and detail == dest
                recipe = {
                    "app_id": app,
                    "name": "Read order details",
                    "steps": [
                        {
                            "op": "invoke",
                            "page_id": normal,
                            "method": "foreground_click",
                            "target": {"role": "Button", "name": "Details"},
                            "routes": {
                                "dest_page_id": dest,
                                "source_pages": [normal, hidden],
                                "order": ["toolbar", "menu"],
                                "command_name": "Details",
                            },
                            "expect": {"kind": "owned_window", "page_id": dest},
                        }
                    ],
                }
                saved, _ = await execute(
                    client, instance, "verify_recipe", recipe, samples[1] + "-01", "menu", hidden
                )
        async with launch(fixture, base / "trial", samples[2]) as instance:
            async with stdio_recorder(exe, profile, instance, True, True) as client:
                same, _ = await execute(
                    client, instance, "verify_recipe", recipe, samples[2] + "-01", "toolbar", normal
                )
                assert same == saved
        folder = base / "replay"
        async with launch(fixture, folder, samples[3], "hidden") as instance:
            async with stdio_recorder(exe, profile, instance, True, True) as client:
                _, first = await execute(
                    client, instance, "run_recipe", saved, samples[3] + "-01", "menu", hidden
                )
                point = tuple(map(int, (folder / "second-row").read_text().split(",")))
                await click(point, instance[0])
                _, second = await execute(
                    client, instance, "run_recipe", saved, samples[3] + "-02", "menu", hidden
                )
                assert first != second
        assert (folder / "routes").read_text().splitlines() == ["menu", "menu"]
        directory = profile / "Windows Desktop Delta"
        for db_path in (directory / "maps" / (app + ".sqlite3"), directory / "recipes.sqlite3"):
            with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
                contents = "\n".join(db.iterdump())
            assert all(prefix not in contents for prefix in samples), db_path.name
        report = {
            "scenario": "read selected order details",
            "transport": "stdio",
            "build": "exe" if exe else "source",
            "learned_routes": ["normal:toolbar", "normal:menu", "hidden:menu"],
            "verified_routes": ["normal:toolbar", "hidden:menu"],
            "replayed_routes": ["menu", "menu"],
            "detail_readbacks": [first, second],
            "detail_page_id": dest,
            "runtime_order_ids_in_maps_or_recipes": False,
            "model_calls": 0,
        }
        if exe:
            digest = sha256()
            with exe.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
            report["exe_sha256"] = digest.hexdigest()
        if output:
            output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.exe, args.output))
