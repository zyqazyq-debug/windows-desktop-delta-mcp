"""Run a pinned-invocation MCP read against an owned WinForms fixture on a separate, never activated desktop."""
from argparse import ArgumentParser
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

import win32con as con
import win32event
import win32process
import win32service

from .run_learning_replay import child, desktop_name


def run_fixture(name, program, baseline):
    if not name.startswith("DeltaFixture_") or desktop_name() != name:
        raise RuntimeError("A dedicated test desktop is required")
    compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    source = Path(__file__).with_name("SettledReadFixture.cs").resolve(strict=True)
    checks = []
    with TemporaryDirectory(prefix="delta-condition-") as tmp:
        fixture = Path(tmp) / "SettledReadFixture.exe"
        subprocess.run([str(compiler), "/nologo", "/optimize+", "/target:exe", "/out:" + str(fixture),
                        "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:System.Web.Extensions.dll",
                        str(source)], check=True, capture_output=True, creationflags=con.CREATE_NO_WINDOW)
        for provider in ("win32", "uia"):
            code = subprocess.run([str(fixture), str(program), provider, "legacy" if baseline else "settled"],
                                  cwd=tmp, capture_output=True, timeout=130, creationflags=con.CREATE_NO_WINDOW)
            if code.stderr or not code.stdout:
                raise RuntimeError("Unexpected fixture output")
            report = json.loads(code.stdout)
            checks.append(report)
    return dict(synthetic=True, private_desktop=True, baseline=baseline, sha256=sha256(program.read_bytes()).hexdigest(),
                fixture_sha256=sha256(source.read_bytes()).hexdigest(), checks=checks,
                ok=all(row["ok"] and row["checks"] == 8 for row in checks))


def main():
    ap = ArgumentParser(description=__doc__)
    ap.add_argument("exe", type=Path)
    ap.add_argument("--baseline", action="store_true")
    ap.add_argument("--output", type=Path, required=True)
    args = ap.parse_args()
    program = args.exe.resolve(strict=True)
    if name := os.environ.get("DELTA_CONDITION_DESKTOP"):
        result = run_fixture(name, program, args.baseline)
        with args.output.open("x", encoding="utf-8") as f:
            json.dump(result, f, indent=2)
        return
    if args.output.exists():
        raise FileExistsError(args.output)
    name = "DeltaFixture_" + uuid4().hex
    rights = con.DESKTOP_CREATEMENU | con.DESKTOP_CREATEWINDOW | con.DESKTOP_READOBJECTS | con.DESKTOP_WRITEOBJECTS
    desktop = win32service.CreateDesktop(name, 0, rights, None)
    try:
        with TemporaryDirectory(prefix="delta-check-") as profile:
            destination = Path(profile) / "result.json"
            env = {**os.environ, "LOCALAPPDATA": profile, "TEMP": profile, "TMP": profile,
                   "DELTA_CONDITION_DESKTOP": name, "PYTHONUTF8": "1"}
            command = [sys.executable, "-B", "-m", "examples.run_settled_read", str(program),
                       "--output", str(destination)] + (["--baseline"] if args.baseline else [])
            with child(command, name, env) as (handle, _):
                if win32event.WaitForSingleObject(handle, 300000) != 0:
                    raise TimeoutError("Fixture timed out")
                if win32process.GetExitCodeProcess(handle):
                    raise RuntimeError("Fixture could not run on its private desktop")
            result = json.loads(destination.read_bytes())
    finally:
        desktop.CloseDesktop()
    args.output.parent.mkdir(exist_ok=True, parents=True)
    with args.output.open("x", encoding="utf-8") as f:
        json.dump(result, f, indent=2)
    print(json.dumps({"ok": result["ok"], "verified": [r.get("checks") for r in result["checks"]]}))
    if not result["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
