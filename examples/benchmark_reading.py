"""Benchmark four synthetic Windows reading cases through a real MCP client."""
import argparse
import asyncio
from contextlib import asynccontextmanager
import ctypes
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Thread, Timer
from time import perf_counter
from uuid import uuid4

import win32gui
import win32process
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from examples.reading_fixture import START_DELAY, REMOVE_PANEL
from examples.run_mcp_read_smoke import NATIVE_TEXT, call, close_owned_window


@asynccontextmanager
async def fixture(module, flag, folder, marker):
    folder.mkdir()
    process = subprocess.Popen([sys.executable, "-m", module, *flag, str(folder)],
                               creationflags=subprocess.CREATE_NO_WINDOW)
    owner = {}
    try:
        for _ in range(100):
            if (folder/marker).exists():
                break
            if process.poll() is not None:
                raise RuntimeError("Synthetic fixture exited at startup")
            await asyncio.sleep(.1)
        owner = json.loads((folder/marker).read_text())
        yield owner
    finally:
        close_owned_window(owner.get("hwnd"), process.pid)
        try:
            await asyncio.to_thread(process.wait, 4)
        except subprocess.TimeoutExpired:
            process.terminate()
            process.wait(5)


class Measurements:
    def __init__(self, repeats):
        import tiktoken
        self.encoder = tiktoken.get_encoding("o200k_base")
        self.repeats = repeats
        self.rows = []

    async def measure(self, label, operation, n=None):
        samples = []
        for _ in range(n or self.repeats):
            start = perf_counter()
            result = await operation()
            ms = (perf_counter()-start)*1000
            compact = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            samples.append((ms, len(compact.encode()), len(self.encoder.encode_ordinary(compact)), result.get("metrics")))
        times = sorted(s[0] for s in samples)
        row = {"case": label, "n": len(samples), "ms_median": round(median(times), 2),
               "ms_p95": round(times[math.ceil(.95*len(times))-1], 2),
               "bytes_median": median(s[1] for s in samples), "tokens_median": median(s[2] for s in samples)}
        if samples[0][3] is not None:
            row["enumeration_ms_median"] = round(median(s[3]["enumeration_ms"] for s in samples), 2)
            row["nodes_visited_median"] = median(s[3]["nodes_visited"] for s in samples)
        self.rows.append(row)
        print(json.dumps(row), flush=True)
        return result


async def native_cases(client, owner, measure):
    target = {k: owner[k] for k in ("hwnd","pid")}
    args = dict(**target, provider="win32", include_metrics=True)
    full = await measure.measure("Win32 · window", lambda: call(client, "inspect_window", **args))
    delta = await measure.measure("Win32 · unchanged delta", lambda: call(client, "inspect_window", **args,
                                                                          since_version=full["version"]))
    assert delta["mode"]=="delta" and not delta["upserted"]
    ref = full["observation_id"]
    branch = "win32:" + str(owner["panel"])
    scoped = await measure.measure("Win32 · live subtree", lambda: call(client, "inspect_window",
                   **args, observation_id=ref, live_root_id=branch))
    assert scoped["metrics"]["nodes_visited"] < full["metrics"]["nodes_visited"]
    await measure.measure("Win32 · cached page", lambda: call(client, "inspect_window", **args, observation_id=scoped["observation_id"]))
    lookup = await measure.measure("Win32 · cached lookup", lambda: call(client, "find_controls",
                   observation_id=ref, query="Ready for review", exact=True))
    assert lookup["matching_count"] == 1
    win32gui.SendMessage(target["hwnd"], START_DELAY, 0, 0)
    hit = await call(client,"wait_for_target",**target,observation_id=ref,root_id=branch,query="Ready for review",
                     exact=True,timeout_ms=4000,interval_ms=100)
    assert hit["status"]=="matched" and hit["samples_this_call"]>1 and hit["scope"]=="subtree", hit
    assert hit["elements"][0]["id"]=="win32:"+str(owner["status"])
    return hit["samples_this_call"]


async def pixel_cases(client, owner, measure):
    if win32gui.GetForegroundWindow()!=owner["hwnd"]:
        ctypes.windll.user32.SwitchToThisWindow(ctypes.c_void_p(owner["hwnd"]), True)
    for _ in range(100):
        if win32gui.GetForegroundWindow()==owner["hwnd"]:
            break
        await asyncio.sleep(.15)
    if win32gui.GetForegroundWindow()!=owner["hwnd"]:
        raise RuntimeError("Bring 'Desktop Delta reading benchmark' to the foreground for its OCR and map test")
    async def ocr():
        result = await client.call_tool("capture_region", {"hwnd":owner["hwnd"],"pid":owner["pid"],"rect":owner["rect"],"language":"en"})
        if result.isError:
            raise RuntimeError(result.content[0].text)
        value = json.loads(result.content[0].text)
        assert "LOCALOCR" in "".join(w["text"] for w in value["words"]).upper().replace(" ", ""), value
        return value
    first = await measure.measure("Canvas · first region OCR", ocr, 1)
    warmed = await measure.measure("Canvas · unchanged region OCR", ocr)
    assert not first["ocr_reused"] and warmed["ocr_reused"]


async def rich_case(client, folder, measure):
    async with fixture("examples.run_mcp_read_smoke", ["--fixture"], folder, "ready.json") as owner:
        args = {k:owner[k] for k in ("hwnd","pid")}
        await measure.measure("RichEdit · window", lambda:call(client,"inspect_window",**args,include_metrics=True))
        async def first_page():
            fresh = await call(client,"inspect_window",**args,limit=1)
            return await call(client,"read_element_text",observation_id=fresh["observation_id"],
                              element_id="uia:"+str(owner["edit"]),limit=180)
        result = await measure.measure("RichEdit · fresh preview + text page",first_page)
        assert result["text"].startswith(NATIVE_TEXT[:16]) and result["next_offset"]
        await measure.measure("RichEdit · pinned next page", lambda:call(client,"read_element_text",
            observation_id=result["observation_id"],element_id=result["element_id"],text_id=result["text_id"],
            offset=result["next_offset"],limit=180))


async def web_case(client, folder, browser, measure):
    ready = Event()
    title = "Desktop Delta H5 " + uuid4().hex[:10]
    marker = "Delayed review paragraph 4172"
    page = (f'<!doctype html><meta charset="utf-8"><title>{title}</title><button>Review</button>'
            '<p id="status">Loading review</p><script>fetch("/ready").then(r=>r.text()).then(t=>'
            'document.getElementById("status").textContent=t)</script>').encode()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/ready":
                ready.wait(30)
                data, mime = marker.encode(), "text/plain"
            else:
                data, mime = (page if self.path=="/" else b""), "text/html"
            self.send_response(200)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1",0),Handler)
    Thread(target=server.serve_forever,daemon=True).start()
    proc = subprocess.Popen([str(browser),"--user-data-dir="+str(folder),"--no-first-run","--no-default-browser-check",
                             "--disable-background-networking","--force-renderer-accessibility",
                             "--app=http://127.0.0.1:"+str(server.server_port)+"/"],creationflags=subprocess.CREATE_NO_WINDOW)
    hwnd = 0
    try:
        for _ in range(100):
            found = []
            def visit(h,_):
                if win32process.GetWindowThreadProcessId(h)[1]==proc.pid and title in win32gui.GetWindowText(h):
                    found.append(h)
                return True
            win32gui.EnumWindows(visit,None)
            if len(found)==1:
                hwnd = found[0]
                break
            await asyncio.sleep(.1)
        assert hwnd
        target=dict(hwnd=hwnd,pid=proc.pid)
        loading=await call(client,"wait_for_target",**target,query="Loading review",exact=True)
        assert loading["status"]=="matched"
        preview=await call(client,"inspect_window",**target,limit=1)
        Timer(.6,ready.set).start()
        hit=await call(client,"wait_for_target",**target,observation_id=preview["observation_id"],query=marker,
                       exact=True,timeout_ms=5000,interval_ms=100)
        assert hit["status"]=="matched" and len(hit["elements"])==1
        view=await measure.measure("H5 · window",lambda:call(client,"inspect_window",**target,include_metrics=True))
        await measure.measure("H5 · cached lookup",lambda:call(client,"find_controls",observation_id=view["observation_id"],query=marker))
        docs = await call(client, "find_controls", observation_id=view["observation_id"], role="Document")
        for document in docs["elements"]:
            scoped = await measure.measure("H5 · live document subtree", lambda: call(
                client, "inspect_window", **target, observation_id=view["observation_id"],
                live_root_id=document["id"], include_metrics=True))
            if scoped["metrics"]["nodes_visited"] < view["metrics"]["nodes_visited"]:
                found = await call(client, "find_controls", observation_id=scoped["observation_id"], query=marker, exact=True)
                if found["matching_count"]:
                    break
        else:
            raise AssertionError("The H5 document subtree did not expose the delayed paragraph")
        return hit["samples_this_call"]
    finally:
        ready.set()
        close_owned_window(hwnd,proc.pid)
        try:
            await asyncio.to_thread(proc.wait, 5)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)
        server.shutdown()
        server.server_close()


async def run(args):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    measures = Measurements(args.samples)
    with TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        base = Path(temp)
        async with fixture("examples.reading_fixture", [], base/"native", "fixture.json") as owner:
            executable = str(args.exe.resolve()) if args.exe else sys.executable
            cmd = ["--mcp"] if args.exe else ["-m","desktop_core.mcp_server"]
            server = StdioServerParameters(command=executable,args=[*cmd,"--read-only"])
            async with stdio_client(server) as (r,w), ClientSession(r,w,read_timeout_seconds=timedelta(seconds=60)) as client:
                await client.initialize()
                polls = await native_cases(client,owner,measures)
                await pixel_cases(client,owner,measures)
                # Destroy only the synthetic anchor. Its duplicate elsewhere is still available.
                target = {k:owner[k] for k in ("hwnd","pid")}
                before = await call(client,"inspect_window",**target,provider="win32")
                win32gui.SendMessage(owner["hwnd"],REMOVE_PANEL,0,0)
                gone = await call(client,"wait_for_target",**target,observation_id=before["observation_id"],
                                  root_id="win32:"+str(owner["panel"]),query="Ready for review")
                assert gone["status"]=="unavailable",gone
                await rich_case(client,base/"rich",measures)
                web_polls = await web_case(client,base/"chrome",args.browser,measures)
    report = {"date":datetime.now(timezone.utc).isoformat(), "windows":platform.version(),
              "transport":"stdio","encoding":"o200k_base","rows":measures.rows,
              "checks":{"win32_scoped_wait_polls":polls,"h5_target_polls":web_polls,
                        "removed_subtree":gone["status"]}}
    if args.output:
        args.output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(json.dumps(report["checks"]), flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--exe",type=Path,help="Frozen server; defaults to the current source checkout")
    parser.add_argument("--browser",type=Path,required=True,help="Chrome or Edge executable (uses an isolated profile)")
    parser.add_argument("--samples",type=int,choices=range(1,31),default=5)
    parser.add_argument("--output",type=Path)
    asyncio.run(run(parser.parse_args()))
