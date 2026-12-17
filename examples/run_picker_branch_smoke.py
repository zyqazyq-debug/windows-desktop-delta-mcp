"""Exercise native Save As file policies from the open dialog without using the shared mouse."""

import argparse
import asyncio
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import win32gui

from .run_branch_smoke import (
    CONTENT,
    ORIGINAL,
    check_counts,
    compile_fixture,
    counts,
    launch,
    learn_confirmation,
    open_calibration_picker,
    owned_dialog,
    request,
    run_with_confirmation_count,
    stdio_recorder,
    tool,
    until,
)


async def run(exe, output):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    results = {}
    with TemporaryDirectory(prefix="delta-native-picker-") as tmp:
        root = Path(tmp)
        target = root / "Editor.exe"
        profile = root / "profile"
        compile_fixture(target)
        calibration = root / "calibration"
        async with launch(target, calibration, "Training", "recipe", activate=False) as instance:
            async with stdio_recorder(exe, profile, instance, False, True) as mcp:
                confirmation = await learn_confirmation(mcp, instance, calibration, "Training.txt")
        for mode in ("verify", "missing_policy", "stop", "late_write", "overwrite"):
            folder = root / mode
            async with launch(
                target,
                folder,
                "Example",
                "recipe-delay" if mode == "late_write" else "recipe",
                activate=False,
            ) as instance:
                pid, owner, _ = instance
                output_path = folder / "Result.txt"
                if mode in {"missing_policy", "stop", "overwrite"}:
                    output_path.write_bytes(ORIGINAL)
                async with stdio_recorder(exe, profile, instance, True, True) as mcp:
                    open_calibration_picker(instance)
                    picker = await owned_dialog(owner, pid)
                    context = await tool(
                        mcp, "recipe_context", hwnd=picker, pid=pid, provider="win32", limit=150
                    )
                    assert context["status"] == "ready", context
                    args = request(
                        (pid, picker, None), output_path, mode if mode in {"stop", "overwrite"} else None
                    )
                    if mode == "verify":
                        names = [
                            x["target"]["automation_id"]
                            for x in context["targets"]
                            if x["target"]["role"] == "Edit"
                            and x["target"].get("automation_id") in {"1148", "1001"}
                            and "set_text" in x["actions"]
                        ]
                        assert len(names) == 1, names
                        page = {"provider": "win32", "page_id": context["page_id"]}
                        recipe = {
                            "app_id": context["app_id"],
                            "name": "Save from the current file dialog",
                            "steps": [
                                {
                                    **page,
                                    "op": "set_text",
                                    "target": {"role": "Edit", "automation_id": names[0]},
                                    "value_param": "output",
                                },
                                {
                                    **page,
                                    "op": "invoke",
                                    "target": {"role": "Button", "automation_id": "1"},
                                    "expect": {
                                        "kind": "file_sha256",
                                        "path_param": "output",
                                        "sha256_param": "hash",
                                        "collision": {
                                            "policy_param": "on_exists",
                                            "confirmation_page_id": confirmation,
                                            "confirm_target": {"role": "Button", "automation_id": "6"},
                                        },
                                    },
                                },
                            ],
                        }
                        receipt = await tool(mcp, "verify_recipe", recipe=recipe, **args)
                        assert receipt["status"] == "verified" and output_path.read_bytes() == CONTENT, (
                            receipt
                        )
                        recipe_id = receipt["recipe_id"]
                    else:
                        args["recipe_id"] = recipe_id
                        if mode == "overwrite":
                            print(
                                "Picker foreground before overwrite",
                                win32gui.GetForegroundWindow() == picker,
                                flush=True,
                            )
                            if win32gui.GetForegroundWindow() != picker:
                                try:
                                    win32gui.SetForegroundWindow(picker)
                                except win32gui.error:
                                    pass
                                await asyncio.sleep(0.2)
                            if win32gui.GetForegroundWindow() != picker:
                                raise RuntimeError(
                                    "Test picker could not acquire foreground without moving the shared mouse"
                                )
                            receipt, confirmed = await run_with_confirmation_count(
                                mcp, args, fixture_hwnd=owner
                            )
                            print(
                                "Overwrite receipt",
                                receipt,
                                "observed confirmations",
                                confirmed,
                                "counts",
                                counts(folder),
                                flush=True,
                            )
                        else:
                            receipt = await tool(mcp, "run_recipe", **args)
                        repeated = await tool(mcp, "run_recipe", **args)
                        assert repeated["existing_request"] and repeated["status"] == receipt["status"], (
                            repeated
                        )
                    if mode in {"verify", "overwrite"}:
                        assert receipt["status"] == "verified" and output_path.read_bytes() == CONTENT, (
                            receipt
                        )
                        measured = check_counts(folder, "menu", saved=1, written=1)
                        if mode == "overwrite":
                            assert confirmed == 1, confirmed
                            measured["native_yes_no_windows"] = confirmed
                    elif mode in {"missing_policy", "stop"}:
                        reason = "file_exists_stop" if mode == "stop" else "file_exists_policy_required"
                        assert receipt.get("reason") == reason and output_path.read_bytes() == ORIGINAL, (
                            receipt
                        )
                        measured = check_counts(folder, "menu")
                    else:
                        assert (
                            receipt.get("reason") == "file_result_unconfirmed" and receipt["can_recheck_file"]
                        ), receipt
                        assert not output_path.exists()
                        measured = check_counts(folder, "menu", saved=1, written=0)
                    results[mode] = {
                        **measured,
                        "status": receipt["status"],
                        "steps_verified": receipt["steps_verified"],
                        "reason": receipt.get("reason"),
                    }
                if mode == "late_write":
                    (folder / "finish-save").touch()

                    async def completed():
                        return counts(folder)["write"] == 1

                    await until(completed, bool, "late file did not finish writing")
                    async with stdio_recorder(exe, profile, instance, True, True) as mcp:
                        receipt = await tool(mcp, "run_recipe", **args)
                        assert (
                            receipt["status"] == "verified"
                            and receipt["existing_request"]
                            and receipt["reconciled"]
                        ), receipt
                        assert output_path.read_bytes() == CONTENT
                        results[mode].update(
                            check_counts(folder, "menu", saved=1, written=1), reconciled=True
                        )
                print(mode, results[mode], flush=True)
    with exe.open("rb") as binary:
        h = sha256()
        for block in iter(lambda: binary.read(1024 * 1024), b""):
            h.update(block)
    report = {
        "transport": "stdio",
        "entry": "already open native Save As, opened once per case by fixture",
        "exe_sha256": h.hexdigest(),
        "scenarios": results,
        "model_calls": 0,
    }
    if output:
        output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    asyncio.run(run(args.exe.resolve(), args.output))
