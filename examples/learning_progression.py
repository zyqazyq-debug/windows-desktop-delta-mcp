"""Gradual use of a saved application list in an isolated replay or an explicit dedicated desktop test."""
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from random import Random
from time import monotonic, sleep
from unittest.mock import patch

import win32api
import win32con as con
import win32gui as gui

from .learning_apps import compile_apps
from .learning_scenarios import specifications, score, summary
from .run_learning_benchmark import index, collect, require, restart_window, write_status

# Each session starts all four fixtures afresh. Interleaving blocks begin new foreground
# episodes. Never feed a planned route, button definition or semantic label to the recorder.
SESSIONS = (
    ("browse", (
        ("Orders", "orders details close close"),
        ("Stock", "catalog item back back"),
        ("Outside", "skip close"),
        ("Notes", "local return"),
        ("Orders", "orders close"),
        ("Stock", "catalog back"),
    )),
    ("dialogs", (
        ("Stock", "catalog item audit ok back back"),
        ("Orders", "recent details print dismiss close close"),
        ("Notes", "local return new cancel"),
        ("Outside", "skip close"),
        ("Stock", "history return"),
        ("Orders", "orders close"),
    )),
    ("search", (
        ("Notes", "tags close new preview done"),
        ("Stock", "new cancel"),
        ("Orders", "search apply reset quit"),
        ("Outside", "skip close"),
        ("Orders", "orders details close close"),
        ("Notes", "local return"),
    )),
    ("similar", (
        ("Orders", "options ok recent close"),
        ("Notes", "work return tags close local return tags close"),
        ("Stock", "new submit close"),
        ("Outside", "skip close"),
        ("Orders", "search apply home"),
        ("Stock", "history return"),
    )),
    ("revisit", (
        ("Notes", "new cancel work return new preview done"),
        ("Orders", "search apply reset apply home"),
        ("Stock", "catalog item audit ok back back new submit close"),
        ("Outside", "skip close"),
        ("Orders", "orders details print dismiss close close"),
        ("Notes", "tags close tags close"),
    )),
    ("interruptions", (
        ("Orders", "recent details"),
        ("Stock", "new"),
        ("Notes", "work return local return"),
        ("Orders", "print dismiss close close"),
        ("Outside", "skip close"),
        ("Stock", "cancel history return new submit close"),
        ("Orders", "options ok search quit"),
        ("Notes", "new preview done"),
    )),
)


@contextmanager
def saved_reader(profile, driver, apps, first):
    """Use the GUI's durable catalog. Restore without supplying PIDs on subsequent launches."""
    from desktop_core.map_library import MapLibrary
    from desktop_core.mcp_server import warm_native_runtime
    warm_native_runtime()
    with ExitStack() as stack:
        for method in ("win32api.SetCursorPos", "win32api.mouse_event", "win32api.keybd_event",
                       "win32gui.SetForegroundWindow", "win32gui.PostMessage", "PIL.ImageGrab.grab"):
            stack.enter_context(patch(method, side_effect=AssertionError(method)))
        stack.enter_context(patch.object(gui, "GetForegroundWindow", driver.foreground))
        stack.enter_context(patch.object(gui, "GetCursorPos", lambda: driver.point))
        stack.enter_context(patch.object(gui, "WindowFromPoint", lambda p: driver.focus if p == driver.point else 0))
        stack.enter_context(patch.object(win32api, "GetAsyncKeyState",
                                         lambda k: 0x8000 if k == con.VK_LBUTTON and driver.down else 0))
        library = MapLibrary(profile, remember=True)
        stack.callback(library.close)
        library.resume_saved()
        if first:
            require(not library.config.entries and not library.error, "Expected a new isolated profile")
            for name in ("Orders", "Stock", "Notes"):
                library.start(apps[name].pid)

        class ReadOnly:
            @staticmethod
            def tool(name, **kwargs):
                require(name in {"list_page_maps", "read_page_map", "read_workflow_candidates"}, "Not read-only")
                return getattr(library, name)(**kwargs)

        yield ReadOnly()


@contextmanager
def packaged_reader(profile, exe, apps, first):
    from .run_task_server_smoke import server, Endpoint
    pids = [apps[name].pid for name in ("Orders", "Stock", "Notes")] if first else []
    with server(exe, profile, "--read-only", map_pids=pids) as (port, _):
        api = Endpoint(port, "/read-only/mcp")
        tools = api.tools()
        require(tools and all(t["annotations"]["readOnlyHint"] for t in tools), "Expected read-only MCP")
        yield api


def progression(root, driver, *, dedicated_exe=None, status=None):
    physical = dedicated_exe is not None
    if physical:
        require(driver is None, "Expected a dedicated desktop without simulated input")
    spec = specifications()
    compile_apps(root, spec, replay=not physical)
    with restart_window(root, spec, physical, len(SESSIONS), 15) as standby:
        return _sessions(root, driver, dedicated_exe, status, spec, standby)


def _sessions(root, driver, dedicated_exe, status, spec, standby):
    physical = dedicated_exe is not None
    if physical:
        from .learning_apps import Desktop, launch
    base = root / "profile"
    base.mkdir()
    profile = base / "Windows Desktop Delta" / "maps"
    expected = set(spec) - {"Outside"}
    rng = Random(583)
    segments = defaultdict(list)
    checkpoints = []
    clicks = included = 0
    active = 0.
    previous = previous_pids = None
    start = monotonic()
    for generation, (scenario, steps) in enumerate(SESSIONS, 1):
        if physical:
            if driver is not None:
                driver.guard()
            driver = Desktop()
        spawn = launch if physical else driver.launch
        write_status(status, scenario=scenario, phase="start", generation=generation, clicks=clicks)
        with ExitStack() as stack:
            apps = {}
            for i, (name, config) in enumerate(spec.items()):
                driver.guard(focus=False)
                apps[name] = stack.enter_context(spawn(root, name, config, i, generation=generation))
            pids = {name: app.pid for name, app in apps.items()}
            if previous_pids:
                require(all(pids[k] != previous_pids[k] for k in pids), "PID unexpectedly reused")
            previous_pids = pids
            if physical:
                client = stack.enter_context(packaged_reader(base, dedicated_exe, apps, first=generation == 1))
            else:
                client = stack.enter_context(saved_reader(profile, driver, apps, first=generation == 1))
            stack.callback(driver.restore)
            driver.guard(focus=False)
            initial = index(client)
            require(set(initial) == expected, "unexpected learning list")
            if previous:
                for name in expected:
                    for key in ("app_id", "page_count", "edge_count", "transition_visits", "page_visits"):
                        require(initial[name][key] == previous[name][key], "Previous graph was lost")
                    require(initial[name]["map_id"] != previous[name]["map_id"], "Map handle was reused")
            then = monotonic()
            for name, commands in steps:
                app = apps[name]
                driver.select(app)
                bucket = [app.state]
                if name in expected:
                    segments[name].append(bucket)
                sleep(rng.uniform(.74, 1.9))
                for cmd in commands.split():
                    write_status(status, scenario=scenario, phase="gesture", generation=generation,
                                 app=name, command=cmd, clicks=clicks)
                    bucket.extend(app.step(driver, cmd, spec[name], hold=rng.uniform(.09, .18)))
                    clicks += 1
                    included += int(name in expected)
                    sleep(rng.choices([rng.uniform(.36, .62), rng.uniform(.82, 1.65),
                                       rng.uniform(2.4, 4.5)], [2, 7, 1])[0])
            sleep(1)
            driver.guard()
            active += monotonic() - then
            for name, app in apps.items():
                actual = (app.folder / "clicks.txt").read_text(encoding="utf-8-sig").splitlines()
                require([line.split()[1] for line in actual] ==
                        [cmd for dest, seq in steps if name == dest for cmd in seq.split()], "Wrong command log")
                require(app.state["page"] == "home", "Incomplete scenario")
            previous, maps, proposals = collect(client, expected)
            report = {name: score(segments[name], maps[name]) for name in sorted(expected)}
            checkpoints.append(dict(scenario=scenario, elapsed_seconds=round(active, 1), clicks=clicks,
                                    included=included, summary=summary(report), candidates=proposals,
                                    applications=report))
            driver.guard()
            write_status(status, scenario=scenario, phase="checked", generation=generation,
                         clicks=clicks, counts=checkpoints[-1]["summary"]["pages"])
            if standby is not None and generation < len(SESSIONS):
                driver.select(standby)
    files = list(profile.glob("*.sqlite3"))
    require({f.stem for f in files} == {"learning-index", *(e["app_id"] for e in previous.values())},
            "Expected three independent maps and the list")
    require(all(b not in f.read_bytes() for f in files for b in
                (b"SYNTH-INPUT-4819", b"SYNTH-PRIVATE-9271", b"Unlisted action")), "Found test input")
    return dict(elapsed_seconds=round(monotonic() - start, 1), active_seconds=round(active, 1),
                independent_databases=len(files)-1, saved_list_restarts=len(SESSIONS)-1,
                unlisted_maps=0, input_canaries_found=False, checkpoints=checkpoints)
