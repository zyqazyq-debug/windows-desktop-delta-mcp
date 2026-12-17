"""Foreground benchmark for a DEDICATED, IDLE Windows test session.

This drives our four synthetic apps with real pointer gestures. Do not use a work desktop.
When restarting, a spare unlisted window holds focus until the next set of fixtures is ready.
The recorder is a separate read-only MCP process. It never sees the ground-truth files.
"""
import argparse
from collections import defaultdict
from contextlib import contextmanager, ExitStack
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic, sleep

import win32gui

if __package__:
    from .learning_apps import Desktop, compile_apps, idle, launch
    from .learning_scenarios import STEPS, score, specifications, summary
    from .run_upgrade_smoke import Client, require
else:
    from learning_apps import Desktop, compile_apps, idle, launch
    from learning_scenarios import STEPS, score, specifications, summary
    from run_upgrade_smoke import Client, require


@contextmanager
def reader(exe, profile, apps):
    command = [str(exe), "--mcp"] if exe else [sys.executable, "-m", "desktop_core.mcp_server"]
    command.append("--read-only")
    for name, app in apps.items():
        if name != "Outside":
            command.extend(["--map-pid", str(app.pid)])
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW, text=True, encoding="utf-8",
                          env={**os.environ, "LOCALAPPDATA": str(profile)}) as proc:
        client = Client(proc)
        try:
            client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "graph-learning", "version": "1"}})
            client.request("notifications/initialized", {}, notification=True)
            tools = client.request("tools/list", {})["tools"]
            require(all(t["annotations"]["readOnlyHint"] for t in tools), "unexpected mutating tool")
            yield client
        finally:
            proc.stdin.close()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()


def index(client):
    apps = client.tool("list_page_maps", limit=100)["applications"]
    return {Path(entry["name"]).stem: entry for entry in apps}


def collect(client, participants, *, contexts=False):
    views = index(client)
    require(set(views) == set(participants), "learning selection changed")
    records = {}
    candidates = {}
    for key, app in views.items():
        args = dict(app_id=app["app_id"], map_id=app["map_id"], limit=100)
        graph = client.tool("read_page_map", **args, review=True)
        require(not graph.get("limited") and graph.get("next_offset") is None, "incomplete fixture map")
        pages = {}
        for p in graph["pages"]:
            detail = client.tool("read_page_map", **args, page_id=p["page_id"], review=contexts)
            require(detail.get("next_offset") is None and not detail.get("reason"), "incomplete page")
            pages[p["page_id"]] = dict(page=detail["page"], incoming=detail["incoming"], fields=detail["fields"],
                                       review=p["review"])
        record = client.tool("read_workflow_candidates", app_id=app["app_id"], map_id=app["map_id"], limit=25)
        candidates[key] = record["count"]
        require(all(c["requires_verification"] for c in record["candidates"]), "automatic replay")
        records[key] = pages
    return views, records, candidates


def write_status(path, **data):
    if path is not None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)


def wait_idle(seconds):
    until = monotonic() + 60
    while idle() < seconds*1000:
        if monotonic() >= until:
            raise RuntimeError("The test session is busy")
        sleep(.5)


@contextmanager
def restart_window(root, specs, physical, cycles, idle_seconds):
    """Keep the foreground on our fixtures when a session ends, without accepting new input.

    Closing a focused application can update GetLastInputInfo on some Windows desktops.
    A separate instance of our unlisted app stays open across restarts. Only its empty
    margin is used to give it focus. A changed timestamp or pointer still stops the run.
    """
    if not physical:
        yield None
        return
    wait_idle(idle_seconds)
    with ExitStack() as stack:
        guard = Desktop()
        standby = None
        if cycles > 1:
            standby = stack.enter_context(launch(root, "Outside", specs["Outside"], 3, generation=0))
        guard.guard(focus=False)
        yield standby


def exercise(root, exe, cycles, dwell, status, *, replay=None):
    ctypes.windll.user32.SetProcessDPIAware()
    specs = specifications()
    specs["Orders"]["home"]["backgroundDelay"] = round((1.22 * dwell + 1.7) * 1000)
    compile_apps(root, specs, replay=replay is not None)
    with restart_window(root, specs, replay is None, cycles, 10) as standby:
        return _cycles(root, exe, cycles, dwell, status, replay, specs, standby)


def _cycles(root, exe, cycles, dwell, status, replay, specs, standby):
    targets = [n for n in specs if n != "Outside"]
    profile = root / "settings"
    episodes = defaultdict(list)
    checkpoints = []
    rng = random.Random(4819)
    clicks = 0
    seconds = 0.
    previous = {}
    base_ids = None
    previous_pids = {}
    label_sets = {k:{c["label"].split(" (")[0] for page in v.values() for c in page["buttons"]}
                  for k,v in specs.items()}
    desktop = None
    for generation in range(1, cycles+1):
        if desktop is not None and replay is None:
            desktop.guard()
        desktop = Desktop() if replay is None else replay
        spawn = launch if replay is None else replay.launch
        observe = reader if replay is None else replay.reader
        with ExitStack() as stack:
            apps = {}
            for i, (name, config) in enumerate(specs.items()):
                desktop.guard(focus=False)
                apps[name] = stack.enter_context(spawn(root, name, config, i, generation=generation))
                write_status(status, phase="start", application=name, cycle=generation)
            require(all(app.pid != previous_pids.get(name) for name, app in apps.items()), "PID unexpectedly reused")
            previous_pids = {name:app.pid for name,app in apps.items()}
            with observe(exe, profile, apps) as client:
                try:
                    initial = index(client)
                    require(set(initial) == set(targets), "unlisted or missing application", list(initial))
                    app_ids = {k:v["app_id"] for k,v in initial.items()}
                    require(len(set(app_ids.values())) == len(targets), "application IDs collided")
                    if previous:
                        require(app_ids == base_ids, "stable key changed")
                        for name in targets:
                            for metric in ("page_count", "edge_count", "transition_visits"):
                                require(initial[name][metric] == previous[name][metric], "map did not resume", [name,metric])
                            require(initial[name]["map_id"] != previous[name]["map_id"], "old map token reused")
                    base_ids = app_ids
                    started = monotonic()
                    background = None
                    gap_checked = False
                    for n, (name, commands) in enumerate(STEPS):
                        app = apps[name]
                        write_status(status, phase="switch", cycle=generation, segment=n, app=name, clicks=clicks)
                        if name == "Orders" and background is not None:
                            changed = app.read(app.state["idx"] + 1)
                            require(changed["via"] == "@background" and changed["page"] == "detail",
                                    "fixture failed to change in background")
                            current = index(client)["Orders"]
                            require(all(current[k] == background[k] for k in
                                        ("page_count", "page_visits", "edge_count", "transition_visits")),
                                    "background change was recorded")
                            app.state = changed
                            gap_checked = True
                        desktop.select(app)
                        if name != "Orders" and background is None and apps["Orders"].state["via"] == "ok":
                            orders = apps["Orders"]
                            require(len((orders.folder / "views.jsonl").read_text(encoding="utf-8-sig").splitlines())
                                    == orders.state["idx"], "background timer fired before focus changed")
                            background = index(client)["Orders"]
                        bucket = [app.state]
                        episodes[name].append(bucket)
                        sleep(max(.66, dwell * rng.uniform(.85,1.15)))
                        for action in commands.split():
                            write_status(status, phase="gesture", cycle=generation, segment=n, app=name,
                                         page=app.state["page"], command=action, clicks=clicks)
                            rows = app.step(desktop, action, specs[name], hold=rng.uniform(.105,.165))
                            bucket.extend(rows)
                            clicks += 1
                            sleep(dwell * rng.uniform(.78,1.22))
                    sleep(1.45)
                    desktop.guard()
                    seconds += monotonic()-started
                    contexts = bool(replay is not None and getattr(replay, "compare_headings", False))
                    previous, maps, suggestions = collect(client, targets, contexts=contexts)
                    report = {name:score(episodes[name], maps[name]) for name in targets}
                    require(gap_checked, "missing background test")
                    require("home -> detail" not in report["Orders"]["mapped_pair_counts"],
                            "learned a shortcut across an application switch")
                    for name, rows in maps.items():
                        own = label_sets[name]
                        others = set.union(*(labels for k,labels in label_sets.items() if k!=name)) - own
                        for item in rows.values():
                            labels = {f.get("name","").split(" (")[0] for f in item["fields"] if f["role"]=="Button"}
                            require(not labels.intersection(others), "foreign control in map", name)
                    checkpoints.append({"cycle":generation, "summary":summary(report), "candidates":suggestions,
                                        "ignored_background_refresh":gap_checked,
                                        "app_pages":{k:v["page_count"] for k,v in previous.items()}})
                    if standby is not None and generation < cycles:
                        desktop.select(standby)
                finally:
                    desktop.restore()
            for name, app in apps.items():
                actual = (app.folder/"clicks.txt").read_text(encoding="utf-8-sig").splitlines()
                planned = [cmd for dest, sequence in STEPS if dest == name for cmd in sequence.split()]
                require([line.split()[1] for line in actual] == planned, "gesture event count mismatch", name)
    map_root = profile / "Windows Desktop Delta" / "maps"
    files = list(map_root.glob("*.sqlite3"))
    require({f.stem for f in files} == set(base_ids.values()), "wrong number of maps")
    for f in files:
        raw = f.read_bytes()
        require(all(b not in raw for b in (b"SYNTH-INPUT-4819", b"SYNTH-PRIVATE-9271", b"Unlisted action")),
                "test values persisted")
    extra = {}
    if contexts:
        from .learning_contexts import assess
        extra["heading_review"] = assess(episodes, maps, specs)
    return dict(sha256=sha256(exe.read_bytes()).hexdigest() if exe else None, fixtures={"Orders":"WinForms",
                "Stock":"WPF","Notes":"WinForms","Outside":"WinForms (excluded)"},
                methodology=("real foreground pointer + native events + UIA + read-only MCP" if replay is None else
                             "isolated replay, simulated foreground and pointer, real native controls + UIA, in-process library"),
                simulated_input=replay is not None,
                active_seconds=round(seconds,1), cycles=cycles, total_clicks=clicks, dwell_seconds=dwell,
                independent_databases=len(files), unlisted_maps=0, foreign_command_labels=0,
                background_refreshes_excluded=cycles, false_background_links=0,
                input_canaries_found=False, checkpoints=checkpoints, summary=summary(report), applications=report, **extra)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dedicated-desktop", required=True, action="store_true", help="Drive real pointer on an idle test desktop")
    parser.add_argument("--exe", type=Path, help="Uses a new source stdio process when omitted")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--status", type=Path)
    parser.add_argument("--cycles", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--dwell", type=float, default=1.35)
    args = parser.parse_args()
    if not .35 <= args.dwell <= 10:
        parser.error("dwell must be between 0.35 and 10 seconds")
    if not win32gui.GetForegroundWindow():
        raise RuntimeError("An interactive desktop is required")
    with TemporaryDirectory(prefix="Delta-Learning-") as temp:
        result = exercise(Path(temp), args.exe.resolve(strict=True) if args.exe else None,
                          args.cycles, args.dwell, args.status)
    args.output.write_text(json.dumps(result, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    write_status(args.status, phase="finished", clicks=result["total_clicks"])
    print(json.dumps(result["summary"]))


if __name__ == "__main__":
    main()
