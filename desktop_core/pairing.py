"""Optional GUI pairing. Keep the local bearer out of commands, URLs, and clipboard text."""
import hmac
import json
import secrets
import subprocess
import sys

from .settings import setting_file


def key_path():
    return setting_file("http-pair").with_suffix(".bin")


def local_key(*, create=False):
    """Read a random, user-protected key. A damaged key never enables anonymous access."""
    import win32crypt

    path = key_path()
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            sealed = win32crypt.CryptProtectData(secrets.token_bytes(32), "Windows Desktop Delta",
                                                  None, None, None, 1)
            try:
                with path.open("xb") as f:
                    f.write(sealed)
            except FileExistsError:
                pass  # Another launcher won the race. Only accept a complete, valid file.
    blob = path.read_bytes()
    if not 0 < len(blob) <= 4096:
        raise ValueError("invalid_pairing")
    key = win32crypt.CryptUnprotectData(blob, None, None, None, 1)[1]
    if len(key) != 32:
        raise ValueError("invalid_pairing")
    return key.hex()


def headers():
    # For a local client's http_headers_helper. Never include the secret in diagnostics.
    return {"Authorization": "Bearer " + local_key()}


def codex_config(url, executable=None):
    exe = str(executable or sys.executable)
    args = [exe]
    if executable is None and not getattr(sys, "frozen", False):
        args += ["-m", "desktop_core.gui"]
    command = subprocess.list2cmdline([*args, "--http-headers"])
    quote = lambda s: json.dumps(s, ensure_ascii=False)
    return ('[mcp_servers.windows-desktop-delta]\n'
            f'url = {quote(url)}\n'
            f'http_headers_helper = {quote(command)}\n'
            'startup_timeout_sec = 30\n')


class PairedService:
    """Check every route, including the fixed-mode endpoints and OPTIONS requests."""
    def __init__(self, app, key, stop_event=None):
        self.app = app
        self.expected = ("Bearer " + key).encode("ascii")
        self.stop_event = stop_event

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            from starlette.responses import Response

            values = [value for k, value in scope.get("headers", ()) if k.lower() == b"authorization"]
            if len(values) != 1 or not hmac.compare_digest(self.expected, values[0]):
                await Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})(scope, receive, send)
                return
            if self.stop_event is not None and self.stop_event.is_set():
                await Response(status_code=503)(scope, receive, send)
                return
        await self.app(scope, receive, send)
