"""Learn from WPF samples and explicit test event hints, then verify the draft via a fresh bundled MCP.

This checks the selected-window sampling, pattern store and replay. It deliberately avoids OS input hooks,
screen capture and physical input. Run on Windows from the repository with the native dependencies installed.
"""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

from desktop_core.page_map import PageMap, structure
from desktop_core.recipe_desktop import native_session
from desktop_core.recipe_spec import Target

if __package__:
    from .run_query_smoke import PARAMS, compile_wpf, target
    from .run_upgrade_smoke import app, events, require, service
else:
    from run_query_smoke import PARAMS, compile_wpf, target
    from run_upgrade_smoke import app, events, require, service


def demonstrate(window, directory):
    import win32con
    import win32gui

    atlas = PageMap(directory)
    hwnd = window["hwnd"]
    try:
        with native_session(window["pid"]) as desktop:
            atlas.attach(desktop.app_id)

            def sample(marker, *, via=None, text=None):
                deadline = monotonic() + 7
                while True:
                    _, obs, page_id = desktop.stable_snapshot(hwnd, "uia")
                    match = [n for n in obs.elements if n.locator.get("automation_id") == marker]
                    if len(match) == 1 and (text is None or match[0].text == text):
                        break
                    require(monotonic() < deadline, "missing fixture state", marker)
                    sleep(.1)
                fields, _ = structure(obs)
                entry = ("invoke_observed", via) if via else None
                owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
                atlas.update(obs.metadata["window_class"], owner, fields, entry, hwnd=hwnd, observation=obs)
                require(atlas.previous == page_id, "sample and live page keys disagree")
                return page_id

            def act(page, aid, value=None):
                role, method = ("Button", "invoke") if value is None else ("Edit", "set_text")
                selector = Target(**target(aid, role))
                _, obs, node = desktop.target(hwnd, page, selector, 3, action=method)
                ticket = desktop.dispatch(hwnd, obs, node, method, value or "", 3, "uia")
                require(ticket.done.wait(5) and ticket.returned, "fixture action unavailable")
                return (role, aid, node.text)

            home = sample("filter")
            act(home, "filter", PARAMS["query"])
            require(sample("filter", text=PARAMS["query"]) == home, "value entered page identity")
            prompt = sample("ack", via=act(home, "query"))
            sample("record", via=act(prompt, "ack"))
            return atlas.read_workflow_candidates()
    finally:
        atlas.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    with TemporaryDirectory(prefix="Delta-Learn-") as tmp:
        root = Path(tmp)
        fixture, profile = root / "Learn.exe", root / "profile"
        directory = profile / "Windows Desktop Delta/maps"
        compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
        report = {"sha256": sha256(exe.read_bytes()).hexdigest(), "samples": "WPF UIA",
                  "signals": "explicit fixture invoke hints", "foreground_hook_tested": False}
        for n in (1, 2):
            folder = root / ("demo-" + str(n))
            with app(fixture, folder, "prompt") as window:
                output = demonstrate(window, directory)
                require(events(folder) == Counter(query=1, dismiss=1), "bad demonstration")
                report["after_demo_" + str(n)] = output["count"]
                require(output["count"] == (0 if n == 1 else 3), "wrong pattern count", output)
        folder = root / "verify"
        with app(fixture, folder, "prompt") as window, service(exe, profile, map_pid=window["pid"]) as client:
            deadline = monotonic() + 5
            while True:
                candidates = client.tool("read_workflow_candidates")
                if candidates["status"] == "ok":
                    break
                require(monotonic() < deadline, "map did not load", candidates)
                sleep(.1)
            require(candidates["count"] == 3 and client.tool("read_recipes")["recipes"] == [], "premature promotion")
            longest = candidates["candidates"][0]
            require(longest.get("parameters") == ["input1"] and longest["transitions"] == 2,
                    "missing input placeholder", longest)
            require(events(folder) == Counter(), "reading a candidate sent input")
            draft = longest["draft"]
            result = client.tool("verify_recipe", **window, recipe=draft, request_id=str(uuid4()),
                                 parameters={"input1": PARAMS["query"]}, timeout_ms=6000)
            require(result["status"] == "verified" and result["steps_verified"] == 3, "verification failed", result)
            require(events(folder) == Counter(query=1, dismiss=1), "unexpected verification events")
            report["candidate"] = {"steps": 3, "observations": longest["observations"],
                                   "parameters": longest["parameters"], "automatic_actions": 0}
        folder = root / "replay"
        with app(fixture, folder, "prompt") as window, service(exe, profile) as client:
            from desktop_core.recipe_activity import RecordingBoundary

            args_run = dict(**window, recipe_id=result["recipe_id"], request_id=str(uuid4()),
                            parameters={"input1": PARAMS["query"]}, timeout_ms=6000)
            boundary = RecordingBoundary(draft["app_id"])
            try:
                require(not boundary.skip_sample(), "app unexpectedly busy")
                again = client.tool("run_recipe", **args_run)
                require(boundary.skip_sample(), "missed separate process replay")
                sleep(.6)
                require(not boundary.skip_sample(), "recording did not resume")
                report["remote_replay_signal"] = "detected_then_resumed"
            finally:
                boundary.close()
            require(again["status"] == "verified", "replay failed", again)
            require(client.tool("run_recipe", **args_run)["existing_request"], "repeat receipt missing")
            require(events(folder) == Counter(query=1, dismiss=1), "unexpected replay events")
            report["replay"] = {"status": again["status"], "steps": again["steps_verified"], "events": dict(events(folder))}
        for file in profile.rglob("*.sqlite3*"):
            data = file.read_bytes()
            for value in [*PARAMS.values(), "DO-NOT-RETURN"]:
                require(value.encode() not in data and value.encode("utf-16le") not in data, "persisted private value")
        report["runtime_data_absent"] = True
        args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report))


if __name__ == "__main__":
    main()
