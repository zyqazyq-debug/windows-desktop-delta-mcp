"""Small per-user preferences shared by the launcher and the MCP service."""
import os
from pathlib import Path


def setting_file(name):
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Windows Desktop Delta" / (name + ".txt")


def read_setting(name):
    try:
        return setting_file(name).read_text(encoding="ascii").strip()
    except (OSError, ValueError):
        return ""


def write_setting(name, value):
    target = setting_file(name)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        pending = target.with_suffix(f".{os.getpid()}.tmp")
        pending.write_text(value, encoding="ascii")
        os.replace(pending, target)
        return True
    except OSError:
        return False
