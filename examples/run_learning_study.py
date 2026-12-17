"""Supplemental benchmarks for passive map learning. Uses a private Win32 desktop only.

python -m examples.run_learning_study timing --trials 10 --output timing.json
python -m examples.run_learning_study progression --output progression.json
python -m examples.run_learning_study revision --output revision.json
python -m examples.run_learning_study entries --output entries.json
No real foreground, pointer, keyboard, work applications or desktop profile are used.
"""
from argparse import ArgumentParser
from contextlib import ExitStack
import ctypes
import json
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import traceback
from uuid import uuid4

import win32con as con
import win32event
import win32process
import win32service

from .learning_apps import compile_apps
from .learning_scenarios import specifications, score
from .run_learning_benchmark import collect, index, require
from .run_learning_replay import child, Replay

DELAYS = (44, 80, 120, 180, 240, 350, 480)


def check_commands(app, expected):
    actual = (app.folder / "clicks.txt").read_text(encoding="utf-8-sig").splitlines()
    require([line.split()[1] for line in actual] == expected, "Unexpected command log")


def timing(root, driver, trials):
    """Compare two control frameworks with otherwise identical receipt paths and static inputs."""
    applications = {"Stock": "WPF", "Receipt": "WinForms"}
    compile_apps(root, applications, replay=True)
    cases = [(name, delay) for delay in DELAYS for name in applications]
    rng = Random(588)
    rng.shuffle(cases)
    rows = []
    started = monotonic()
    for generation, (name, delay) in enumerate(cases):
        spec = specifications()["Stock"]
        spec["flash"]["delay"] = delay
        with ExitStack() as stack:
            app = stack.enter_context(driver.launch(root, name, spec, 0, generation=generation))
            profile = root / f"profile-{generation}"
            client = stack.enter_context(driver.reader(None, profile, {name: app}))
            driver.select(app)
            stack.callback(driver.restore)
            sleep(.85)
            episode = [app.state]
            elapsed = []
            actions = ["new", "submit", "close"]
            for _ in range(trials):
                for command in actions:
                    states = app.step(driver, command, spec, rng.uniform(.105, .165))
                    if command == "submit":
                        require([e["page"] for e in states] == ["flash", "done"], "Unexpected transition")
                        elapsed.append(states[1]["ms"] - states[0]["ms"])
                    episode.extend(states)
                    sleep(rng.uniform(.34, .53))
            sleep(.8)
            check_commands(app, actions * trials)
            _, maps, _ = collect(client, [name])
            result = score([episode], maps[name])
            require(result["truth_page_counts"]["flash"] == trials, "Missing transient display")
            pairs = result["mapped_pair_counts"]
            item = dict(framework=applications[name], delay_ms=delay, trials=trials,
                        elapsed_ms=elapsed, flash=result["mapped_page_counts"].get("flash", 0),
                        arrived=pairs.get("entry -> flash", 0), departed=pairs.get("flash -> done", 0),
                        shortcuts=pairs.get("entry -> done", 0), unmapped=len(result["unmatched_nodes"]),
                        other_extras=[p for p in result["unexpected_pairs"] if p != "entry -> done"],
                        entry=result["mapped_page_counts"].get("entry", 0),
                        done=result["mapped_page_counts"].get("done", 0))
            rows.append(item)
            print(json.dumps(item), flush=True)
    return dict(trials_per_condition=trials, elapsed_seconds=round(monotonic()-started, 1),
                rows=sorted(rows, key=lambda e: (e["framework"], e["delay_ms"])))


def revision(root, driver):
    """First show a genuinely direct route. Then run a version with a staging page, preserving the map."""
    compile_apps(root, ["Stock"], replay=True)
    profile = root / "profile"
    checkpoints = []
    ids = []
    previous_pid = None
    started = monotonic()
    for phase in (1, 2):
        spec = specifications()["Stock"]
        if phase == 1:
            spec["entry"]["buttons"][0]["destination"] = "done"
        else:
            spec["flash"]["delay"] = 480
        with ExitStack() as stack:
            app = stack.enter_context(driver.launch(root, "Stock", spec, 0, generation=phase))
            require(app.pid != previous_pid, "PID unexpectedly reused")
            previous_pid = app.pid
            client = stack.enter_context(driver.reader(None, profile, {"Stock": app}))
            driver.select(app)
            stack.callback(driver.restore)
            sleep(1)
            commands = ["new", "submit", "close"] * 3
            evidence = []
            for command in commands:
                states = app.step(driver, command, spec, .135)
                if command == "submit":
                    evidence.append([s["page"] for s in states])
                sleep(.69)
            check_commands(app, commands)
            require(evidence == ([["done"]] if phase == 1 else [["flash", "done"]]) * 3,
                    "Unexpected fixture submissions")
            sleep(.55)
            meta = index(client)["Stock"]
            ids.append(meta["app_id"])
            _, maps, _ = collect(client, ["Stock"])
            labels = {f["automation_id"]: pid for pid, page in maps["Stock"].items()
                      for f in page["fields"] if f["role"] == "Button" and f.get("automation_id")}
            args = dict(app_id=meta["app_id"], map_id=meta["map_id"])
            done = client.tool("read_page_map", **args, page_id=labels["close"], review=True)
            direct = next(e for e in done["incoming"] if e["from"] == labels["submit"])
            possible = direct.get("possible_intermediate_pages", [])
            require(direct["visits"] == 3, "Old route counts were changed")
            paths = client.tool("read_workflow_candidates", **args, limit=25)
            require(paths["next_offset"] is None, "Unexpected pagination")
            affected = [p for p in paths["candidates"] if any(
                e["via"].get("automation_id") == "submit" for e in p["path"])]
            require(affected, "No repeated submission paths")
            if phase == 1:
                require(not possible and all("draft" in p for p in affected), "False positive")
            else:
                require(possible == [labels["review"]] and done["page"]["review"]["possible_skipped_page"],
                        "Intermediate page not identified")
                require(all(p.get("reason") == "possible_skipped_page" and "draft" not in p and
                            p.get("possible_intermediate_pages") == possible for p in affected),
                        "Unreviewed trajectory remained available")
            checkpoints.append(dict(submission_path=evidence[0], direct_route_count=direct["visits"],
                                    total_finish_visits=done["page"]["visits"],
                                    possible_intermediate=["flash"] if possible else [],
                                    affected_paths=len(affected),
                                    drafts_with_submit=sum("draft" in p for p in affected),
                                    blocked_for_review=sum(p.get("reason") == "possible_skipped_page"
                                                           for p in affected),
                                    other_drafts=sum("draft" in p for p in paths["candidates"] if p not in affected)))
    require(len(set(ids)) == 1, "Wrong application identity")
    return dict(elapsed_seconds=round(monotonic()-started, 1), app_id_preserved=True,
                checkpoints=checkpoints, total_clicks=18)


def entry_study(root, driver):
    """Exercise the same two ambiguous commands with and without independently matching headings."""
    from .learning_contexts import reviewed

    compile_apps(root, ["Notes"], replay=True)
    cases = [
        ("default", False, "Work notes", "Personal notes", False),
        ("matched", True, "Work notes", "Personal notes", False),
        ("unrelated", True, "Private heading A", "Private heading B", False),
        ("near_match", True, "Work notes 2", "personal Notes", False),
        ("same_page", True, "Shared notebook", "Personal notes", True),
        ("one_matches", True, "Work notes", "Different title", False),
    ]
    rows = []
    started = monotonic()
    for n, (case, enabled, first, second, same_page) in enumerate(cases):
        spec = specifications()["Notes"]
        spec["work"]["title"], spec["personal"]["title"] = first, second
        if same_page:
            spec["home"]["buttons"][1]["destination"] = "work"
        driver.compare_headings = enabled
        profile = root / f"entry-test-{n}"
        with ExitStack() as stack:
            app = stack.enter_context(driver.launch(root, "Notes", spec, 0, generation=n))
            client = stack.enter_context(driver.reader(None, profile, {"Notes": app}))
            driver.select(app)
            stack.callback(driver.restore)
            sleep(.85)
            episode = [app.state]
            actions = ["work", "return", "local", "return"] * 2
            for command in actions:
                episode.extend(app.step(driver, command, spec, .135))
                sleep(.55)
            sleep(.55)
            check_commands(app, actions)
            info, maps, _ = collect(client, ["Notes"], contexts=True)
            captured = info["Notes"]
            require(bool(captured["check_headings"]) == enabled, "Unexpected heading preference")
            require(captured["page_count"] == 2, "Unexpected raw graph size")
            items = maps["Notes"]
            layout = [p for p in items.values() if p["review"].get("multiple_entries")]
            require(len(layout) == 1 and len(layout[0]["incoming"]) == 2, "Lost a named entry")
            split = layout[0]["review"].get("distinct_entries", 0)
            detail = reviewed([episode], items, spec)
            paths = client.tool("read_workflow_candidates", app_id=captured["app_id"],
                                map_id=captured["map_id"], limit=25)
            candidates = paths["candidates"]
            blocked = sum(p.get("reason") == "distinct_entries" and "draft" not in p for p in candidates)
            if case == "matched":
                require(split == 2 and blocked == len(candidates) > 0, "Unrestricted ambiguous path")
                require(detail["resolved_pages"] == ["personal", "work"], "Missing observed context")
            else:
                require(not split and not detail["resolved_pages"], "Inferred a heading from a route alone")
            require(not any(detail[k]["extra_visits"] for k in ("pages", "pairs", "commands")),
                    "Extra context attribution")
            rows.append(dict(case=case, enabled=enabled, incoming=len(layout[0]["incoming"]),
                             confirmed=detail["confirmed_entries"], separate=split, blocked_paths=blocked,
                             raw_pages=captured["page_count"], resolved=detail["resolved_pages"]))
        for path in profile.rglob("*.sqlite3"):
            data = path.read_bytes()
            for canary in ("Private heading A", "Private heading B", "Different title", "Shared notebook",
                           "Work notes 2", "personal Notes"):
                for encoding in ("utf-8", "utf-16-le"):
                    require(canary.encode(encoding) not in data, "Stored heading text")
    return dict(elapsed_seconds=round(monotonic()-started, 1), cases=rows, clicks=8*len(cases),
                unexpected_contexts=0, heading_canaries_found=False)


def execute(name, args):
    ctypes.windll.user32.SetProcessDPIAware()
    driver = Replay(name)
    with TemporaryDirectory(prefix="Delta-Study-") as tmp:
        if args.study == "timing":
            result = timing(Path(tmp), driver, args.trials)
        elif args.study == "entries":
            result = entry_study(Path(tmp), driver)
        elif args.study == "revision":
            result = revision(Path(tmp), driver)
        else:
            from .learning_progression import progression
            result = progression(Path(tmp), driver)
    return dict(study=args.study, simulated_input=True, ui_automation=True, **result)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("study", choices=("timing", "progression", "revision", "entries"))
    parser.add_argument("--trials", type=int, default=10, choices=range(1, 31))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if name := os.environ.get("DELTA_STUDY_DESKTOP"):
        try:
            result = execute(name, args)
            args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
        except Exception:
            args.output.with_suffix(".error").write_text(traceback.format_exc(), encoding="utf-8")
            raise
        return
    name = "DeltaFixture_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desktop = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="Delta-Study-") as tmp:
            output = Path(tmp) / "study.json"
            env = {**os.environ, "LOCALAPPDATA": tmp, "TEMP": tmp, "TMP": tmp,
                   "DELTA_STUDY_DESKTOP": name, "PYTHONUTF8": "1"}
            command = [sys.executable, "-m", "examples.run_learning_study", args.study,
                       "--trials", str(args.trials), "--output", output]
            with child(command, name, env) as (handle, _):
                timeout = 1200 + 90 * args.trials
                if win32event.WaitForSingleObject(handle, timeout*1000) != 0:
                    raise TimeoutError("Study timed out")
                error = output.with_suffix(".error")
                if error.exists():
                    raise RuntimeError(error.read_text(encoding="utf-8"))
                require(win32process.GetExitCodeProcess(handle) == 0, "Study failed to start")
            payload = json.loads(output.read_text(encoding="utf-8"))
            require(payload["study"] == args.study and payload["simulated_input"], "Unexpected result")
            args.output.write_bytes(output.read_bytes())
            print(json.dumps({"study": args.study, "seconds": payload["elapsed_seconds"]}))
    finally:
        desktop.CloseDesktop()


if __name__ == "__main__":
    main()
