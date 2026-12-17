"""Exercise learned routes and collision branches against an isolated Windows editor over MCP."""

import argparse
import asyncio
import ctypes
from hashlib import sha256
import json
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

import win32con
import win32gui
import win32process

from .run_page_map_smoke import (
    click,
    compile_fixture,
    gui_recorder,
    inspect_map,
    last_popup,
    launch,
    menu_point_at,
    owned_at,
    stdio_recorder,
    until,
)
from .run_recipe_smoke import author, count, tool


CONTENT = b"Verified desktop recipe"
EXPECTED = sha256(CONTENT).hexdigest()
ORIGINAL = b"Previous content must survive without a policy"


def counts(folder):
    routes = folder / "routes"
    return {
        "routes": routes.read_text().splitlines() if routes.exists() else [],
        "open": count(folder, "open-count"),
        "save": count(folder, "save-count"),
        "write": count(folder, "write-count"),
    }


def check_counts(folder, route=None, *, saved=0, written=0):
    result = counts(folder)
    assert result == {
        "routes": [route] if route else [],
        "open": int(bool(route)),
        "save": saved,
        "write": written,
    }, result
    return result


async def owned_dialog(parent, pid):
    async def match():
        hwnd = last_popup(parent)
        if (
            hwnd
            and hwnd != parent
            and win32gui.IsWindow(hwnd)
            and win32gui.IsWindowVisible(hwnd)
            and win32gui.GetClassName(hwnd) == "#32770"
            and win32process.GetWindowThreadProcessId(hwnd)[1] == pid
            and win32gui.GetWindow(hwnd, win32con.GW_OWNER) == parent
        ):
            return hwnd
        # GetLastActivePopup may walk to a higher owner's popup rather than its nested dialog.
        matches = []

        def collect(child, _):
            if (
                win32gui.IsWindowVisible(child)
                and win32gui.GetClassName(child) == "#32770"
                and win32process.GetWindowThreadProcessId(child)[1] == pid
                and win32gui.GetWindow(child, win32con.GW_OWNER) == parent
            ):
                matches.append(child)
            return True

        win32gui.EnumWindows(collect, None)
        return matches[0] if len(matches) == 1 else None

    return await until(match, bool, "owned fixture dialog did not appear")


async def wait_closed(hwnd):
    async def closed():
        return not win32gui.IsWindow(hwnd)

    await until(closed, bool, "fixture dialog did not close")


async def run_with_confirmation_count(client, args, fixture_hwnd=None):
    """Count real, visible Yes/No windows owned by this fixture's Save As dialog."""
    confirmations = set()
    fixture_hwnd = fixture_hwnd or args["hwnd"]
    task = asyncio.create_task(tool(client, "run_recipe", **args))
    while not task.done():

        def collect(hwnd, _):
            if (
                not win32gui.IsWindowVisible(hwnd)
                or win32process.GetWindowThreadProcessId(hwnd)[1] != args["pid"]
                or win32gui.GetClassName(hwnd) != "#32770"
            ):
                return True
            owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
            if (
                owner
                and owner != fixture_hwnd
                and win32gui.GetWindow(owner, win32con.GW_OWNER) == fixture_hwnd
            ):
                try:
                    if win32gui.GetDlgItem(hwnd, win32con.IDYES) and win32gui.GetDlgItem(hwnd, win32con.IDNO):
                        confirmations.add(hwnd)
                except OSError:
                    pass
            return True

        win32gui.EnumWindows(collect, None)
        await asyncio.sleep(0.015)
    return await task, len(confirmations)


async def teach(client, instance, route):
    pid, hwnd, toolbar_point = instance
    context = await tool(client, "recipe_context", pid=pid, hwnd=hwnd)
    source = context["page_id"]
    before = await until(
        lambda: inspect_map(client),
        lambda state: state["pid"] == pid and any(p["page_id"] == source for p in state["pages"]),
        "map did not record current source page",
    )
    visits = next(p["visits"] for p in before["pages"] if p["page_id"] == source)
    previous = {p["page_id"]: p["visits"] for p in before["pages"]}
    if route == "toolbar":
        await click(toolbar_point, pid, hover_seconds=0)
    else:
        menu = win32gui.GetMenu(hwnd)
        submenu = win32gui.GetSubMenu(menu, 0)
        await click(menu_point_at(hwnd, menu, 0), pid, hover_seconds=0)

        async def active_menu():
            point = menu_point_at(hwnd, submenu, 0)
            if (
                point
                and owned_at(point, pid)
                and win32gui.GetClassName(win32gui.WindowFromPoint(point)) == "#32768"
            ):
                return point

        await click(await until(active_menu, bool, "fixture's file menu did not open"), pid, hover_seconds=0)
    picker = await owned_dialog(hwnd, pid)
    try:
        live = await tool(client, "recipe_context", hwnd=picker, pid=pid, provider="uia")
        assert live["status"] == "ready", live
        destination = live["page_id"]
        last_state = {}

        async def route_observed():
            nonlocal last_state
            state = await inspect_map(client)
            last_state = state
            if not any(p["page_id"] == destination and p["owned_window"]
                       and p["visits"] > previous.get(destination, 0) for p in state["pages"]):
                return None
            detail = await inspect_map(client, map_id=state["map_id"], page_id=destination)
            last_state = detail
            return next(
                (
                    e
                    for e in detail["incoming"]
                    if e["from"] == source
                    and e.get("via")
                    and e["via"].get("container") == ("ToolBar" if route == "toolbar" else "MenuBar")
                    and e["via"].get("name") == "Save As"
                ),
                None,
            )

        try:
            edge = await until(route_observed, bool, f"map did not identify the {route} opening action")
        except AssertionError:
            print("Route evidence", source, destination, last_state, flush=True)
            raise
    finally:
        if win32gui.IsWindow(picker):
            win32gui.PostMessage(picker, win32con.WM_CLOSE, 0, 0)
        await wait_closed(picker)
    await until(
        lambda: inspect_map(client),
        lambda s: any(p["page_id"] == source and p["visits"] > visits for p in s["pages"]),
        "map did not observe the return to the source page",
    )
    return source, destination, edge


def open_calibration_picker(instance):
    """Open the known fixture menu during selector calibration, outside the learned map."""
    pid, hwnd, _ = instance
    if win32process.GetWindowThreadProcessId(hwnd)[1] != pid or not win32gui.IsWindowEnabled(hwnd):
        raise RuntimeError("Calibration editor unavailable")
    submenu = win32gui.GetSubMenu(win32gui.GetMenu(hwnd), 0)
    if win32gui.GetMenuItemCount(submenu) != 1:
        raise RuntimeError("Fixture menu changed")
    command = ctypes.windll.user32.GetMenuItemID(ctypes.c_void_p(submenu), 0)
    if not 0 < command <= 65535:
        raise RuntimeError("Fixture Save As command unavailable")
    win32gui.PostMessage(hwnd, win32con.WM_COMMAND, command, 0)


async def learn_confirmation(client, instance, folder, filename):
    pid, hwnd, _ = instance
    path = folder / filename
    path.write_bytes(ORIGINAL)
    open_calibration_picker(instance)
    picker = await owned_dialog(hwnd, pid)
    try:
        save = win32gui.GetDlgItem(picker, win32con.IDOK)
        assert win32gui.IsWindowVisible(save) and win32gui.IsWindowEnabled(save)
        win32gui.PostMessage(save, win32con.BM_CLICK, 0, 0)
        confirmation = await owned_dialog(picker, pid)
        context = await tool(
            client,
            "recipe_context",
            pid=pid,
            hwnd=confirmation,
            provider="win32",
            actionable_only=False,
            limit=150,
        )
        assert any(
            t["target"].get("automation_id") == "6" and t["target"]["role"] == "Button"
            for t in context["targets"]
        ), context
        labels = []

        def read_label(child, _):
            if win32gui.GetClassName(child) == "Static":
                label = win32gui.GetWindowText(child)
                if label:
                    labels.append(label)
            return True

        win32gui.EnumChildWindows(confirmation, read_label, None)
        assert any(path.name.casefold() in label.casefold() for label in labels), labels
        win32gui.PostMessage(win32gui.GetDlgItem(confirmation, win32con.IDNO), win32con.BM_CLICK, 0, 0)
        await wait_closed(confirmation)
        assert path.read_bytes() == ORIGINAL
        print("Synthetic overwrite prompt", json.dumps(labels, ensure_ascii=True), flush=True)
        return context["page_id"]
    finally:
        win32gui.PostMessage(picker, win32con.WM_CLOSE, 0, 0)
        await wait_closed(picker)


async def learn(exe, recorder, base, target, profile):
    calibration = base / "author"
    # The investigator deliberately opens/cancels a collision prompt here. Keep this
    # fixture-only calibration session out of the user's demonstrated route map.
    async with launch(target, calibration, "Training", "recipe") as instance:
        async with recorder(exe, base / "author-profile", instance, False, True) as client:
            definition = await author(client, instance, open_calibration_picker)
            confirm_page = await learn_confirmation(client, instance, calibration, "Training.txt")
    folder = base / "learn-visible"
    async with launch(target, folder, "Training", "recipe") as instance:
        async with recorder(exe, profile, instance, False, True) as client:
            normal, dest, toolbar_edge = await teach(client, instance, "toolbar")
            same, dest_again, menu_edge = await teach(client, instance, "menu")
            assert same == normal and dest_again == dest, (same, normal, dest_again, dest)
    async with launch(target, base / "learn-hidden", "Hidden", "recipe-hidden") as instance:
        async with recorder(exe, profile, instance, True, True) as client:
            hidden, dest_again, hidden_edge = await teach(client, instance, "menu")
            assert hidden != normal and dest == dest_again
    definition["name"] = "Save using a learned route and a filename collision policy"
    definition["steps"][0]["routes"] = {
        "dest_page_id": dest,
        "source_pages": [normal, hidden],
        "order": ["toolbar", "menu"],
        "command_name": "Save As",
    }
    definition["steps"][-1]["expect"]["collision"] = {
        "policy_param": "on_exists",
        "confirmation_page_id": confirm_page,
        "confirm_target": {"role": "Button", "automation_id": "6"},
    }
    return definition, {
        "normal": normal,
        "hidden": hidden,
        "destination": dest,
        "edges": [toolbar_edge, menu_edge, hidden_edge],
        "confirmation_page": confirm_page,
    }


def request(instance, output, policy=None):
    parameters = {"output": str(output), "hash": EXPECTED}
    if policy is not None:
        parameters["on_exists"] = policy
    return {
        "request_id": str(uuid4()),
        "pid": instance[0],
        "hwnd": instance[1],
        "parameters": parameters,
        "timeout_ms": 3300,
    }


def chosen(receipt, kind, page):
    assert any(
        item["step"] == 1 and item["kind"] == kind and item["page_id"] == page
        for item in receipt.get("route_choices", [])
    ), receipt


async def run(exe, transport, output):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    recorder = gui_recorder if transport == "http" else stdio_recorder
    with TemporaryDirectory(prefix="delta-branches-") as root:
        base = Path(root)
        if exe and transport == "http":
            exe = Path(shutil.copyfile(exe, base / "WindowsDesktopDelta.exe")).resolve()
        target, profile = base / "RouteEditor.exe", base / "profile"
        compile_fixture(target)
        plan, learned = await learn(exe, recorder, base, target, profile)
        print(
            "Learned normal toolbar, normal and hidden menu; destination and confirmation sampled", flush=True
        )
        scenarios = {}
        verified = None
        for layout, route in (("normal", "toolbar"), ("hidden", "menu")):
            folder = base / ("verify-" + layout)
            async with launch(target, folder, "Verify", "recipe-" + layout) as instance:
                async with recorder(exe, profile, instance, True, True) as client:
                    dest = folder / "Result.txt"
                    if layout == "hidden":
                        untried = await tool(
                            client, "run_recipe", recipe_id=verified, **request(instance, dest)
                        )
                        assert (
                            untried["status"] == "needs_review"
                            and untried.get("reason") == "route_not_verified"
                        ), untried
                        scenarios["unverified_menu"] = check_counts(folder)
                    receipt = await tool(client, "verify_recipe", recipe=plan, **request(instance, dest))
                    if receipt["status"] != "verified":
                        print("Unexpected verification result", layout, receipt, counts(folder), flush=True)
                        overview = await inspect_map(client)
                        for page in overview["pages"]:
                            detail = await inspect_map(
                                client, map_id=overview["map_id"], page_id=page["page_id"]
                            )
                            print("Map incoming", page["page_id"], detail["incoming"], flush=True)
                    assert receipt["status"] == "verified" and dest.read_bytes() == CONTENT, receipt
                    chosen(receipt, route, learned[layout])
                    assert verified in (None, receipt["recipe_id"])
                    verified = receipt["recipe_id"]
                    scenarios["verify_" + layout] = check_counts(folder, route, saved=1, written=1)
        for label, layout, options, policy in (
            ("toolbar_hidden", "hidden", "recipe-hidden", None),
            ("slow_dialog", "normal", "recipe-slow", None),
            ("no_policy", "normal", "recipe", None),
            ("stop_policy", "normal", "recipe", "stop"),
            ("overwrite", "normal", "recipe", "overwrite"),
            ("delayed_write", "normal", "recipe-delay", None),
        ):
            folder = base / label
            async with launch(target, folder, "Replay", options) as instance:
                dest = folder / "Result.txt"
                if label in {"no_policy", "stop_policy", "overwrite"}:
                    dest.write_bytes(ORIGINAL)
                args = {**request(instance, dest, policy), "recipe_id": verified}
                async with recorder(exe, profile, instance, True, True) as client:
                    start = monotonic()
                    if label == "overwrite":
                        receipt, confirmation_count = await run_with_confirmation_count(client, args)
                    else:
                        receipt = await tool(client, "run_recipe", **args)
                    elapsed = monotonic() - start
                    route = "menu" if layout == "hidden" else "toolbar"
                    print(label, receipt.get("status"), receipt.get("reason"), counts(folder), flush=True)
                    if label in {"no_policy", "stop_policy"}:
                        expected_reason = (
                            "file_exists_stop" if label == "stop_policy" else "file_exists_policy_required"
                        )
                        assert (
                            receipt.get("reason") == expected_reason and receipt["status"] == "needs_review"
                        ), receipt
                        assert dest.read_bytes() == ORIGINAL
                        scenarios[label] = check_counts(folder)
                    elif label == "delayed_write":
                        assert (
                            receipt.get("reason") == "file_result_unconfirmed" and receipt["can_recheck_file"]
                        ), receipt
                        again = await tool(client, "run_recipe", **args)
                        assert (
                            again["existing_request"]
                            and again["status"] == "needs_review"
                            and not dest.exists()
                        ), again
                        check_counts(folder, route, saved=1, written=0)
                    else:
                        assert receipt["status"] == "verified" and dest.read_bytes() == CONTENT, receipt
                        chosen(receipt, route, learned[layout])
                        again = await tool(client, "run_recipe", **args)
                        assert again["existing_request"] and again["status"] == "verified", again
                        scenarios[label] = check_counts(folder, route, saved=1, written=1)
                        if label == "overwrite":
                            assert confirmation_count == 1, confirmation_count
                            scenarios[label]["confirmation_windows"] = confirmation_count
                        if label == "slow_dialog":
                            assert elapsed >= 0.9, elapsed
                            scenarios[label]["elapsed_ms"] = round(elapsed * 1000)
                if label == "delayed_write":
                    (folder / "finish-save").touch()

                    async def finished():
                        return dest.is_file() and count(folder, "write-count") == 1

                    await until(finished, bool, "fixture did not finish writing")
                    async with recorder(exe, profile, instance, True, True) as client:
                        resolved = await tool(client, "run_recipe", **args)
                        assert (
                            resolved["status"] == "verified"
                            and resolved["existing_request"]
                            and resolved["reconciled"]
                        ), resolved
                        assert dest.read_bytes() == CONTENT
                        scenarios[label] = {
                            **check_counts(folder, route, saved=1, written=1),
                            "reconciled_after_restart": True,
                        }
        report = {
            "transport": transport,
            "build": "exe" if exe else "source",
            "map": learned,
            "scenarios": scenarios,
            "model_calls": 0,
        }
        if exe:
            with exe.open("rb") as binary:
                digest = sha256()
                for block in iter(lambda: binary.read(1024 * 1024), b""):
                    digest.update(block)
            report["exe_sha256"] = digest.hexdigest()
        if output:
            output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps(report, ensure_ascii=True), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--transport", choices=["stdio", "http"], default="http")
    args = parser.parse_args()
    asyncio.run(run(args.exe, args.transport, args.output))
