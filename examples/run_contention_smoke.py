"""Two independent stdio MCP processes race on a synthetic WPF task. No mouse or keyboard input."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

if __package__:
    from .run_query_smoke import DATA, PARAMS, TASK, Trials, app, compile_wpf, events, prepare, require, service
else:
    from run_query_smoke import DATA, PARAMS, TASK, Trials, app, compile_wpf, events, prepare, require, service


def check_fields(result):
    require(result.get("output", {}).get("fields") == DATA, "order data mismatch", result.get("status"))


def run_pair(root, fixture, first, peer):
    work = root / uuid4().hex
    work.mkdir()
    with app(fixture, work / "other", "multi") as other, app(fixture, work / "active", "slowMulti") as active:
        original = dict(request_id=str(uuid4()), parameters=PARAMS, timeout_ms=8000, task_key=TASK, **active)
        later = {**original, "request_id": str(uuid4()), **other}
        with ThreadPoolExecutor(max_workers=1) as worker:
            job = worker.submit(first.tool, "run_task", **original)
            deadline = monotonic() + 12
            while monotonic() < deadline and not job.done():
                try:
                    if events(work / "active")["query"]:
                        break
                except PermissionError:
                    pass  # File.AppendAllText can still be closing the event log.
                sleep(.02)
            require(not job.done(), "first task did not stay active for the overlap check")
            require(events(work / "active") == Counter(query=1), "first query not observed")
            status = peer.tool("read_task_status", request_id=original["request_id"])
            require(status["status"] == "running" and status["next_action"] == "read_status",
                    "missing in-flight receipt", status)
            for call in (original, later):
                busy = peer.tool("run_task", **call)
                require(busy["status"] == "busy" and busy.get("reason") == "application_in_use"
                        and busy.get("next_action") == "retry_same_request",
                        "contending call was not blocked", busy)
            pending = peer.tool("read_task_status", request_id=later["request_id"])
            require(pending["status"] == "unknown_request" and not events(work / "other"),
                    "busy task claimed or executed", pending)
            completed = job.result(timeout=30)
        require(completed["status"] == "verified", "original request failed", completed)
        check_fields(completed)
        retry = peer.tool("run_task", **original)
        require(retry.get("existing_request") and retry.get("next_action") == "read_task_output"
                and "output" not in retry, "did not reuse first receipt", retry)
        recovery = peer.tool("read_task_output", **active, request_id=original["request_id"], parameters=PARAMS)
        check_fields(recovery)
        conflict = peer.tool("run_task", **{**original, "parameters": {**PARAMS, "number": "OTHER-SYNTHETIC"}})
        require(conflict["status"] == "request_conflict", "changed input was accepted", conflict)
        require(not events(work / "other"), "peer window received an early action")
        next_result = peer.tool("run_task", **later)
        require(next_result["status"] == "verified", "new request could not resume after busy", next_result)
        check_fields(next_result)
        current = first.tool("run_task", **later)
        require(current.get("existing_request") and current.get("status") == "verified",
                "first service did not recognize second receipt", current)
        totals = {key: dict(events(work / key)) for key in ("active", "other")}
        require(all(v == {"query": 1, "correct": 1} for v in totals.values()), "unexpected actions", totals)
        return {"in_flight": status["status"], "same_id": "busy", "other_id": "busy",
                "early_actions_in_other_window": 0, "retry": retry["next_action"],
                "recovered": recovery["status"], "changed_input": conflict["status"],
                "other_id_after_release": next_result["status"], "events": totals}


def exercise(exe, root):
    profile = root / "profile"
    fixture = root / "DeltaContention.exe"
    compile_wpf(Path(__file__).with_name("QueryFixture.cs"), fixture)
    with service(exe, profile) as author:
        trials = Trials(root, fixture, prepare(root, fixture, author))
        trials.run(author, "multi", verify="multi", bind=True, expect_events={"correct": 1})
    with service(exe, profile, tasks_only=True) as left, service(exe, profile, tasks_only=True) as right:
        require(left.process.pid != right.process.pid, "distinct MCP processes required")
        pairs = [run_pair(root, fixture, a, b) for a, b in ((left, right), (right, left))]
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "transport": "2 x stdio --tasks-only",
            "fixture": "WPF", "shared_profile": True, "pairs": pairs}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Contention-") as tmp:
        result = exercise(args.exe.resolve(strict=True), Path(tmp))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
