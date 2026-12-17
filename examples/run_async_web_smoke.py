"""Verify a delayed local H5 result, immutable client snapshot and reconstructable deltas."""

import argparse
import asyncio
from contextlib import contextmanager
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer
from uuid import uuid4

if __package__:
    from .run_mcp_read_smoke import browser_fixture
    from .run_upgrade_smoke import require, service
else:
    from run_mcp_read_smoke import browser_fixture
    from run_upgrade_smoke import require, service


@contextmanager
def sample_page(title):
    route = "/" + uuid4().hex
    waiting, release = Event(), Event()
    body = f"""<!doctype html><meta charset="utf-8"><title>{title}</title>
    <main><h1>Sample order</h1>
    <p>Item 0007</p><p>In store</p><p>Collection point</p>
    <button type="button" id="result">Waiting for order</button></main>
    <script>
    fetch('{route}/ready').then(r => r.text()).then(s => {{
        document.getElementById('result').textContent = s;
    }});
    </script>""".encode("utf-8")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == route:
                content, mime = body, "text/html"
            elif self.path == route + "/ready":
                waiting.set()
                if not release.wait(35):
                    return self.send_error(408)
                content, mime = b"Order ready", "text/plain"
            else:
                return self.send_error(404)
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{route}", waiting, release
        finally:
            release.set()
            server.shutdown()
            worker.join(timeout=3)


def reconstruct(baseline, delta):
    old = {c["id"]: c for c in baseline["elements"]}
    for key in delta["removed_ids"]:
        del old[key]
    old.update({c["id"]: c for c in delta["upserted"]})
    order = delta.get("element_order", list(old))
    require(len(order) == len(old) and set(order) == set(old), "invalid order in delta")
    return [old[key] for key in order]


def read(client, window, release, samples):
    before = {"role": "Button", "query": "Waiting for order", "exact": True}
    after = {**before, "query": "Order ready"}
    initial = client.tool("wait_for_target", **window, **before, timeout_ms=6000, interval_ms=200)
    require(initial["status"] == "matched", "loading control not found", initial["status"])
    base = client.tool("inspect_window", **window, limit=200)
    ref = base["observation_id"]
    require(base["mode"] == "baseline" and base["next_offset"] is None, "incomplete baseline")
    require(client.tool("find_controls", observation_id=ref, **before)["matching_count"] == 1, "missing initial label")
    require(client.tool("find_controls", observation_id=ref, **after)["matching_count"] == 0, "premature result")
    timer = Timer(1.2, release.set)
    timer.start()
    try:
        hit = client.tool("wait_for_target", **window, **after, timeout_ms=7000, interval_ms=200)
    finally:
        timer.cancel()
        timer.join()
        release.set()
    require(hit.get("status") == "matched" and hit.get("matching_count") == 1,
            "late result not found", hit.get("status"))
    require(hit["samples_this_call"] > 1, "result arrived before the first poll completed")
    require(client.tool("find_controls", observation_id=ref, **after)["matching_count"] == 0, "snapshot mutated")
    delta = client.tool("inspect_window", **window, limit=200, since_version=base["version"])
    require(delta["mode"] == "delta" and delta["base_version"] == base["version"], "lost baseline")
    require(any(e["role"] == "Button" and e["text"] == "Order ready" for e in delta["upserted"]),
            "changed button missing")
    current = client.tool("inspect_window", **window, limit=200, observation_id=delta["observation_id"])
    require(current["elements"] == reconstruct(base, delta), "delta did not reconstruct elements")
    for field in ("matching_count", "next_offset", "web_content", "title"):
        require(current.get(field) == delta["metadata_changes"].get(field, base.get(field)), "metadata mismatch", field)
    steady = client.tool("inspect_window", **window, limit=200, since_version=delta["version"])
    require(steady["mode"] == "delta" and not any(steady.get(k) for k in
            ("removed_ids", "upserted", "element_order", "metadata_changes")), "page still changing")
    payloads = {"web_baseline": base, "web_changed": delta, "web_steady": steady}
    if samples:
        samples.write_text(json.dumps(payloads, ensure_ascii=False), encoding="utf-8")
    sizes = {k: len(json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
             for k, v in payloads.items()}
    return {"held_ms": 1200, "elapsed_ms": hit["elapsed_ms"], "polls": hit["samples_this_call"],
            "prior_snapshot_unchanged": True, "reconstructed": True, "baseline_nodes": len(base["elements"]),
            "upserted": len(delta["upserted"]), "removed": len(delta["removed_ids"]),
            "steady_delta_empty": True, "bytes": sizes}


async def exercise(exe, browser, root, samples):
    title = "Desktop Delta delayed " + uuid4().hex[:10]
    with service(exe, root / "profile", readonly=True) as client, sample_page(title) as (url, waiting, release):
        async with browser_fixture(browser, root, title, url) as window:
            require(waiting.wait(8), "local page did not start its delayed request")
            checks = read(client, window, release, samples)
    return {"sha256": sha256(exe.read_bytes()).hexdigest(), "browser": browser.name, "transport": "stdio --read-only",
            **checks}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=Path, help="Optional transient synthetic payloads for measuring tokens")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="Delta-Web-", ignore_cleanup_errors=True) as tmp:
        result = asyncio.run(exercise(args.exe.resolve(strict=True), args.browser.resolve(strict=True), Path(tmp), args.samples))
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))


if __name__ == "__main__":
    main()
