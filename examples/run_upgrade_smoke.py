"""Verify an old order recipe, then replay it against two real, ambiguous WinForms buttons."""

import argparse
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import threading
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from uuid import uuid4

if __package__:
    from .triage_recipe_evidence import triage
else:
    from triage_recipe_evidence import triage


DETAIL = {"role": "Button", "name": "详情"}
FILTER = {"role": "Edit", "name": "Order filter"}
RESULT = {"role": "Edit", "name": "Selected order"}
PRIVATE_FILTER = "SYNTHETIC-QUERY-AT-RUNTIME"
PRIVATE_ORDER = "SYNTHETIC-ORDER-17"


def require(condition, message, evidence=None):
    if not condition:
        raise AssertionError(f"{message}: {json.dumps(evidence, ensure_ascii=True)}")


class Client:
    """A single serialized JSON-RPC connection, with a bounded wait for every reply."""

    def __init__(self, process):
        self.process = process
        self.sequence = 0
        self.lines = Queue()
        self.lock = threading.Lock()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        finally:
            self.lines.put(None)

    def request(self, method, params, *, notification=False):
        with self.lock:
            self.sequence += 1
            outgoing = {"jsonrpc": "2.0", "method": method, "params": params}
            if not notification:
                outgoing["id"] = self.sequence
            self.process.stdin.write(json.dumps(outgoing) + "\n")
            self.process.stdin.flush()
            if notification:
                return
            deadline = monotonic() + 45
            while True:
                try:
                    line = self.lines.get(timeout=max(0, deadline - monotonic()))
                except Empty:
                    raise TimeoutError(f"MCP timed out: {method}") from None
                if line is None:
                    raise RuntimeError(f"MCP exited while handling {method}")
                message = json.loads(line)
                if message.get("id") == self.sequence:
                    if "error" in message:
                        raise RuntimeError(message["error"])
                    return message["result"]

    def tool(self, name, **arguments):
        response = self.request("tools/call", {"name": name, "arguments": arguments})
        if response.get("isError"):
            raise RuntimeError((name, response["content"]))
        return response["structuredContent"]


@contextmanager
def service(exe, profile, *, readonly=False, map_pid=None, tasks_only=False, document=None):
    args = [str(exe), "--mcp"] + (["--read-only"] if readonly else [])
    if tasks_only:
        args.append("--tasks-only")
    if document is not None:
        args.extend(["--document", str(document)])
    if map_pid is not None:
        args.extend(["--map-pid", str(map_pid)])
    with subprocess.Popen(
        args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW,
        env={**os.environ, "LOCALAPPDATA": str(profile)},
    ) as process:
        client = Client(process)
        try:
            client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                          "clientInfo": {"name": "upgrade-check", "version": "1"}})
            client.request("notifications/initialized", {}, notification=True)
            yield client
        finally:
            process.stdin.close()
            try:
                process.wait(8)
            except subprocess.TimeoutExpired:
                process.kill()


@contextmanager
def upgrade_boundary(reader, request):
    import win32event

    name = "Local\\DesktopDeltaUpgrade-" + uuid4().hex
    ask = win32event.CreateEvent(None, False, False, name + "-ask")
    reply = win32event.CreateEvent(None, False, False, name + "-reply")
    load = win32event.CreateEvent(None, True, False, name + "-load")
    stop = threading.Event()
    observed = []
    errors = []

    def check():
        while not stop.is_set():
            if win32event.WaitForSingleObject(ask, 100) != win32event.WAIT_OBJECT_0:
                continue
            try:
                status = reader.tool("read_recipes", request_id=request)
                if status.get("steps_verified") == 1 and status.get("status") == "running":
                    observed.append(status["steps_verified"])
                    win32event.SetEvent(load)
            except Exception as exc:
                errors.append(str(exc))
            finally:
                win32event.SetEvent(reply)

    worker = threading.Thread(target=check, daemon=True)
    worker.start()
    try:
        yield name, observed
        require(not errors, "MCP status reader failed during layout change", errors)
    finally:
        stop.set()
        worker.join(48)
        for handle in (ask, reply, load):
            handle.Close()


def compile_fixture(source, target):
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/out:" + str(target),
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", str(source)],
                   check=True, creationflags=subprocess.CREATE_NO_WINDOW)


@contextmanager
def app(fixture, folder, mode, gate="-"):
    folder.mkdir()
    with subprocess.Popen([str(fixture), str(folder), mode, gate]) as process:
        try:
            ready = folder / "ready"
            limit = monotonic() + 15
            while not ready.is_file():
                if process.poll() is not None or monotonic() >= limit:
                    raise RuntimeError(f"Fixture failed to start: {mode}")
                sleep(0.05)
            yield {"pid": process.pid, "hwnd": int(ready.read_text())}
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(8)


def events(folder):
    path = folder / "events.txt"
    return Counter(path.read_text(encoding="utf-8").splitlines()) if path.is_file() else Counter()


def context(client, window):
    page = client.tool("recipe_context", **window, actionable_only=False, limit=120)
    require(page.get("status") == "ready", "fixture context unavailable", page)
    return page


def candidate_plan(page):
    page_id = page["page_id"]
    selectors = [item["target"] for item in page["targets"]]
    for target in (FILTER, RESULT, DETAIL):
        require(sum(all(node.get(k) == v for k, v in target.items()) for node in selectors) == 1,
                "old selector must be unique", {"target": target, "available": selectors})
    return {
        "name": "Query an order then read its details",
        "app_id": page["app_id"],
        "steps": [
            {"op": "set_text", "page_id": page_id, "target": FILTER, "value_param": "query"},
            {"op": "invoke", "page_id": page_id, "target": DETAIL, "expect": {
                "kind": "control_value", "page_id": page_id, "target": RESULT, "value_param": "number"}},
        ],
    }


def verify(client, window, recipe, params):
    result = client.tool("verify_recipe", **window, recipe=recipe, parameters=params,
                         request_id=str(uuid4()), timeout_ms=6500)
    require(result.get("status") == "verified", "fixture recipe verification failed", result)
    return result["recipe_id"]


def stopped(client, reader, window, recipe_id, params, request_id, expected_prior, old_page):
    args = dict(window, recipe_id=recipe_id, parameters=params, request_id=request_id, timeout_ms=6500)
    receipt = client.tool("run_recipe", **args)
    # Preserve the real error/status in the redirected LG test log if evidence is missing.
    print(json.dumps(receipt, ensure_ascii=True), flush=True)
    require((receipt.get("status"), receipt.get("next_action"), receipt.get("reason")) ==
            ("needs_review", "review_evidence", "page_changed"), "expected upgrade to stop", receipt)
    evidence = receipt["evidence"]
    current = context(reader, window)
    require(evidence["expected_page_id"] == old_page and
            evidence["current_page_id"] == current["page_id"] != old_page, "mismatched page IDs", evidence)
    require(evidence["selector"] == DETAIL and evidence["provider"] == "uia", "old selector lost", evidence)
    parents = {item["parent"]["name"] for item in evidence["candidates"]}
    require(evidence["matching_count"] == len(evidence["candidates"]) == 2 and
            not evidence["truncated"] and parents == {"Order actions", "Invoice actions"},
            "ambiguous button/parent evidence incomplete", evidence)
    require(all(item.get("role") == "Button" and item.get("name") == DETAIL["name"]
                for item in evidence["candidates"]), "different button labels", evidence)
    require(evidence["last_verified_step"] == expected_prior and
            receipt["steps_verified"] == (1 if expected_prior else 0), "last verified step incorrect", receipt)
    for marker in (PRIVATE_FILTER, PRIVATE_ORDER):
        require(marker not in json.dumps(receipt), "runtime value found in failure receipt")
    reread = reader.tool("read_recipes", request_id=request_id)
    repeat = client.tool("run_recipe", **args)
    require(reread == receipt and repeat.get("existing_request") and repeat.get("evidence") == evidence,
            "status or same-UUID recheck lost evidence", {"reread": reread, "repeat": repeat})
    known = triage(receipt, {"name": "Order actions"})
    unknown = triage(receipt)
    require(known.get("decision") == "propose_selector" and
            known["selector"]["within"].get("name") == "Order actions",
            "known parent did not yield a scoped proposal", known)
    require(unknown.get("decision") == "needs_ai", "unresolved rule should prepare AI handoff", unknown)
    return {"reason": receipt["reason"], "next_action": receipt["next_action"], "evidence": evidence,
            "known_parent": known, "unknown_parent": unknown, "same_uuid_evidence_equal": True,
            "readonly_receipt_equal": True}


def run(exe, source):
    with TemporaryDirectory(prefix="delta-order-upgrade-") as tmp:
        base = Path(tmp)
        fixture = base / "OrderSearch.exe"
        compile_fixture(source, fixture)
        params = {"query": PRIVATE_FILTER, "number": PRIVATE_ORDER}
        with service(exe, base / "profile") as client, service(exe, base / "profile", readonly=True) as reader:
            with app(fixture, base / "v1", "old") as window:
                page = context(reader, window)
                plan = candidate_plan(page)
                recipe_id = verify(client, window, plan, params)
            old_counts = events(base / "v1")
            require(old_counts == {"query": 1, "order-detail": 1}, "old recipe click counts", old_counts)
            one_step = dict(plan, name="Read order details", steps=plan["steps"][1:])
            with app(fixture, base / "v1-one", "old") as window:
                one_id = verify(client, window, one_step, {"number": PRIVATE_ORDER})
            request = str(uuid4())
            with upgrade_boundary(reader, request) as (gate, observations):
                with app(fixture, base / "v2-query", "upgrade", gate) as window:
                    late = stopped(client, reader, window, recipe_id, params, request,
                                   {"step": 1, "op": "set_text"}, page["page_id"])
                require(observations, "new controls appeared before step one was verified")
            late_counts = events(base / "v2-query")
            require(late_counts == {"query": 1, "upgrade-visible": 1},
                    "upgrade dispatched a detail button or repeated the query", late_counts)
            with app(fixture, base / "v2-start", "upgraded") as window:
                startup = stopped(client, reader, window, one_id, {"number": PRIVATE_ORDER}, str(uuid4()),
                                  None, page["page_id"])
            initial_counts = events(base / "v2-start")
            require(initial_counts == {"upgrade-visible": 1}, "upgraded startup executed an action", initial_counts)
            with app(fixture, base / "v2-repair", "upgraded") as window:
                new_page = context(reader, window)["page_id"]
                old_step = one_step["steps"][0]
                repair_step = dict(old_step, target=late["known_parent"]["selector"], page_id=new_page,
                                   expect=dict(old_step["expect"], page_id=new_page))
                repair = dict(one_step, name="Read details within approved order actions", steps=[repair_step])
                verify(client, window, repair, {"number": PRIVATE_ORDER})
            repair_counts = events(base / "v2-repair")
            require(repair_counts == {"upgrade-visible": 1, "order-detail": 1},
                    "scoped verification selected the wrong group", repair_counts)
        return {
            "host": os.environ["COMPUTERNAME"], "transport": "stdio", "fixture": "synthetic WinForms orders",
            "exe_sha256": sha256(exe.read_bytes()).hexdigest(), "fixture_sha256": sha256(fixture.read_bytes()).hexdigest(),
            "old_layout": {"verified": True, "actions": old_counts},
            "upgrade_after_query": dict(late, fixture_events=late_counts),
            "upgraded_at_start": dict(startup, fixture_events=initial_counts),
            "independent_candidate_verification": {"status": "verified", "selector": repair_step["target"],
                                                   "order_clicks": repair_counts["order-detail"],
                                                   "invoice_clicks": repair_counts["invoice-detail"]},
            "upgraded_detail_clicks": {"order": late_counts["order-detail"] + initial_counts["order-detail"],
                                       "invoice": late_counts["invoice-detail"] + initial_counts["invoice-detail"]},
            "model_calls": 0,
        }


def approved_fixture_selector(selector):
    """Accept data selectors for the synthetic order-detail action only."""
    if not isinstance(selector, dict) or set(selector) - {"role", "name", "automation_id", "within"}:
        raise ValueError("Expected a single detail button selector")
    if (selector.get("role"), selector.get("name")) != ("Button", DETAIL["name"]):
        raise ValueError("Only the synthetic detail button can be verified")
    if "automation_id" in selector and selector["automation_id"] != "orderDetails":
        raise ValueError("Unsupported button identity for this scenario")
    parent = selector.get("within")
    if not isinstance(parent, dict) or set(parent) - {"role", "name", "automation_id"}:
        raise ValueError("Expected a scoped group selector")
    if parent.get("role") != "Group" or not ({"name", "automation_id"} & parent.keys()):
        raise ValueError("The parent must identify the synthetic order group")
    if (("name" in parent and parent["name"] != "Order actions") or
            ("automation_id" in parent and parent["automation_id"] != "orderActions")):
        raise ValueError("Only the synthetic order group can be verified")
    return selector


def run_candidate(exe, source, selector):
    selector = approved_fixture_selector(selector)
    with TemporaryDirectory(prefix="delta-order-upgrade-") as tmp:
        base = Path(tmp)
        fixture = base / "OrderSearch.exe"
        compile_fixture(source, fixture)
        with service(exe, base / "profile") as client, app(fixture, base / "candidate", "upgraded") as window:
            page = context(client, window)
            page_id = page["page_id"]
            observed = client.tool("inspect_window", **window, provider="uia", limit=1)
            parent = client.tool("find_controls", observation_id=observed["observation_id"], role="Group",
                                 query="Order actions", exact=True)
            require(parent["matching_count"] == 1, "order group must be unique")
            find = dict(observation_id=observed["observation_id"], role="Button", query=DETAIL["name"], exact=True)
            all_buttons = client.tool("find_controls", **find)["matching_count"]
            in_group = client.tool("find_controls", **find, root_id=parent["elements"][0]["id"])["matching_count"]
            require((all_buttons, in_group) == (2, 1), "expected two detail buttons and one in the order group")
            step = {"op": "invoke", "page_id": page_id, "target": selector, "expect": {
                "kind": "control_value", "page_id": page_id, "target": RESULT, "value_param": "number"}}
            recipe = {"app_id": page["app_id"], "name": "Validate proposed order details selector", "steps": [step]}
            verified = verify(client, window, recipe, {"number": PRIVATE_ORDER})
            after = client.tool("inspect_window", **window, provider="uia", limit=1)
            order = client.tool("find_controls", observation_id=after["observation_id"], role="Edit",
                                query=PRIVATE_ORDER, exact=True)
            require(order["matching_count"] == 1, "fresh snapshot missing expected synthetic order number")
            readback = client.tool("read_element_text", observation_id=after["observation_id"],
                                   element_id=order["elements"][0]["id"])
            require(readback.get("status") == "observed" and readback.get("text") == PRIVATE_ORDER,
                    "order number readback did not match")
        counts = events(base / "candidate")
        require(counts == {"upgrade-visible": 1, "order-detail": 1}, "unexpected independent click count", counts)
        return {"host": os.environ["COMPUTERNAME"], "exe_sha256": sha256(exe.read_bytes()).hexdigest(),
                "transport": "stdio", "fixture": "synthetic WinForms orders", "mode": "candidate_only",
                "selector": selector, "page_id": page_id, "buttons_in_window": all_buttons,
                "buttons_in_scoped_group": in_group, "recipe_id": verified, "status": "verified",
                "order_readback": readback["text"], "order_clicks": counts["order-detail"],
                "invoice_clicks": counts["invoice-detail"], "model_calls_during_verification": 0}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture-source", type=Path, default=Path(__file__).with_name("UpgradeFixture.cs"))
    parser.add_argument("--candidate-selector", type=Path,
                        help="Verify only this JSON selector in a fresh synthetic upgraded order app")
    args = parser.parse_args()
    exe, source = args.exe.resolve(), args.fixture_source.resolve()
    if args.candidate_selector:
        candidate = json.loads(args.candidate_selector.read_text(encoding="utf-8-sig"))
        report = run_candidate(exe, source, candidate)
    else:
        report = run(exe, source)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Passed. Report: {args.output}", flush=True)
