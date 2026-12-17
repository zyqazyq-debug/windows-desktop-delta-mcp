"""Only for an explicitly authorized and idle test PC. This drives the real foreground pointer.

The packaged GUI uses a new temporary profile, an ephemeral loopback read-only service, and
four synthetic Windows applications. The excluded app also holds focus between sessions using
a spare window. Only the first of six launches receives the three allowed PIDs.
For a private replay with no pointer input, use examples.run_learning_study progression instead.
"""
import argparse
import ctypes
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import win32gui

from .learning_progression import progression
from .run_learning_benchmark import write_status, require


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dedicated-desktop", action="store_true", required=True)
    parser.add_argument("--exe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--status", type=Path)
    args = parser.parse_args()
    exe = args.exe.resolve(strict=True)
    require(win32gui.GetForegroundWindow(), "An interactive desktop is required")
    ctypes.windll.user32.SetProcessDPIAware()
    checksum = sha256(exe.read_bytes()).hexdigest()
    with TemporaryDirectory(prefix="Delta-Progression-") as tmp:
        result = progression(Path(tmp), None, dedicated_exe=exe, status=args.status)
    require(sha256(exe.read_bytes()).hexdigest() == checksum, "Executable changed during test")
    result.update(study="progression", simulated_input=False, sha256=checksum,
                  transport="GUI Streamable HTTP read-only", ui_automation=True,
                  approved_apps=3, launches_with_pids=1, launches_without_pids=5)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    last = result["checkpoints"][-1]
    write_status(args.status, phase="finished", clicks=last["clicks"])
    print(json.dumps(last["summary"]))


if __name__ == "__main__":
    main()
