"""MCP entry point for the interactive Windows desktop."""
import base64
import json
import os
import stat
from collections import Counter
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4
from time import monotonic, sleep
from typing import Any, Literal

from mcp.server.fastmcp import FastMCP
from mcp.types import ImageContent, TextContent, ToolAnnotations

from .models import Action
from .reading import chromium_content, find_matches, preview_match, text_page
from .windows import WindowsBackend
from .windows_input import keyboard_focus, send_left_click, send_unicode

_snapshots = {}
_frames = {}
_view_versions = {}
_ocr_detectors = {}
_text_reads = {}
CHROMIUM_RECHECK_SECONDS = 0.35
MAX_CAPTURED_TEXT = 262144


def inspect_output_file(path: str, include_sha256: bool = False) -> dict[str, Any]:
    """Read metadata and optionally a bounded SHA-256 of one explicitly named local output file."""
    import win32file

    source = Path(path)
    if not source.is_absolute() or len(source.drive) != 2 or not source.drive.endswith(":"):
        raise ValueError("absolute_local_file_path_required")
    if win32file.GetDriveType(source.anchor) not in {win32file.DRIVE_FIXED, win32file.DRIVE_REMOVABLE,
                                                win32file.DRIVE_RAMDISK}:
        raise ValueError("local_volume_required")
    try:
        source = source.resolve(strict=True)
    except FileNotFoundError:
        return {"status": "missing", "path": path}
    if len(source.drive) != 2 or win32file.GetDriveType(source.anchor) not in {
        win32file.DRIVE_FIXED, win32file.DRIVE_REMOVABLE, win32file.DRIVE_RAMDISK
    }:
        raise ValueError("local_volume_required")
    try:
        info = source.stat()
        if not stat.S_ISREG(info.st_mode):
            return {"status": "not_regular_file", "path": path}
        result = {"status": "observed", "path": path, "size_bytes": info.st_size,
                  "last_write_unix_ns": info.st_mtime_ns, "file_id": str(info.st_ino)}
        if include_sha256:
            max_hash_bytes = 64 * 1024 * 1024
            if info.st_size > max_hash_bytes:
                return {**result, "hash_status": "size_limit"}
            digest = sha256()
            with source.open("rb") as stream:
                before = os.fstat(stream.fileno())
                remaining = max_hash_bytes + 1
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        break
                    digest.update(chunk)
                    remaining -= len(chunk)
                after = os.fstat(stream.fileno())
            latest = source.stat()
            def version(item):
                return item.st_dev, item.st_ino, item.st_size, item.st_mtime_ns

            if not remaining or not (version(info) == version(before) == version(after) == version(latest)):
                return {"status": "changed_during_read", "path": path}
            result["sha256"] = digest.hexdigest()
        return result
    except FileNotFoundError:
        return {"status": "changed_during_read", "path": path}
    except PermissionError:
        return {"status": "unreadable", "path": path}

def wait_for_output_file(path: str, expected_sha256: str, timeout_ms: int = 3000) -> dict[str, Any]:
    """Wait for a local output file to match a known content hash."""
    expected = expected_sha256.lower()
    if len(expected) != 64 or any(character not in "0123456789abcdef" for character in expected):
        raise ValueError("invalid_sha256")
    if not 0 <= timeout_ms <= 10000:
        raise ValueError("timeout_out_of_range")
    deadline = monotonic() + timeout_ms / 1000
    while True:
        evidence = inspect_output_file(path, include_sha256=True)
        if evidence.get("sha256") == expected:
            return {"status": "matched", "evidence": evidence}
        if evidence.get("hash_status") == "size_limit" or evidence["status"] == "not_regular_file":
            return {"status": "unverifiable", "evidence": evidence}
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"status": "timeout", "evidence": evidence}
        sleep(min(0.1, remaining))

def desktop_overview(pid: int | None = None) -> dict[str, Any]:
    """List visible top-level windows, optionally filtered by PID, and report the global foreground."""
    import win32gui as gui
    import win32process as process

    windows = []

    def collect(hwnd, _):
        if gui.IsWindowVisible(hwnd):
            windows.append({
                "hwnd": hwnd, "pid": process.GetWindowThreadProcessId(hwnd)[1],
                "title": gui.GetWindowText(hwnd), "class_name": gui.GetClassName(hwnd),
                "minimized": bool(gui.IsIconic(hwnd)),
                "enabled": bool(gui.IsWindowEnabled(hwnd)), "owner": gui.GetWindow(hwnd, 4),
                "screen_bounds": gui.GetWindowRect(hwnd),
            })
        return True

    gui.EnumWindows(collect, None)
    return {"foreground_hwnd": gui.GetForegroundWindow(),
            "windows": [window for window in windows if pid is None or window["pid"] == pid]}


def _cached_snapshot(observation_id):
    saved = _snapshots.get(observation_id)
    if saved is None or monotonic() >= saved[0]:
        _snapshots.pop(observation_id, None)
        raise ValueError("observation_expired_or_consumed")
    return saved[1], saved[2]


def _sample_window(backend, initial_read):
    observation = backend.observe()
    state = chromium_content(observation)
    samples = 1
    if initial_read and state in {"shell_only", "document_node_only"}:
        sleep(CHROMIUM_RECHECK_SECONDS)
        observation = backend.observe()
        samples = 2
    return observation, samples


def inspect_window(hwnd: int, pid: int, provider: str = "uia",
                   region: tuple[int, int, int, int] | None = None,
                   actionable_only: bool = False, offset: int = 0, limit: int = 80,
                   observation_id: str | None = None, parent_id: str | None = None,
                   since_version: str | None = None) -> dict[str, Any]:
    """Read a control page or its changes since a previous version of the same scope."""
    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("invalid_pagination")
    if region is not None and not (0 <= region[0] < region[2] and 0 <= region[1] < region[3]):
        raise ValueError("invalid_region")
    if provider not in {"uia", "win32"}:
        raise ValueError("unsupported_provider")
    now = monotonic()
    for key, (expires, _, _) in list(_snapshots.items()):
        if expires <= now:
            del _snapshots[key]
    samples = 0
    if observation_id is not None:
        backend, observation = _cached_snapshot(observation_id)
        if (backend.hwnd, backend.pid) != (hwnd, pid):
            raise ValueError("observation_window_mismatch")
    else:
        if parent_id and since_version is None:
            raise ValueError("parent_requires_observation_id_or_version")
        backend = WindowsBackend(hwnd, pid, Path("runtime-data/mcp"), backend=provider, screenshots=False)
        requested_scope = (hwnd, pid, provider, region, actionable_only, offset, limit, parent_id)
        prior = _view_versions.get(since_version)
        new_baseline = prior is None or prior[0] <= now or prior[1] != requested_scope
        observation, samples = _sample_window(backend, initial_read=new_baseline)
        if len(_snapshots) >= 32:
            del _snapshots[next(iter(_snapshots))]
        _snapshots[observation.id] = (monotonic()+30, backend, observation)
    elements = observation.elements
    child_counts = Counter(element.parent_id for element in elements)
    if parent_id is not None:
        if parent_id:
            if since_version is None:
                observation.element(parent_id)
        elements = [element for element in elements if element.parent_id == (parent_id or None)]
    if actionable_only:
        elements = [element for element in elements if element.enabled and element.actions]
    if region is not None:
        x1, y1, x2, y2 = region
        elements = [element for element in elements
                    if element.box[0] < x2 and element.box[2] > x1
                    and element.box[1] < y2 and element.box[3] > y1]
    page = elements[offset:offset+limit]
    view = {"observation_id": observation.id, "hwnd": hwnd, "pid": pid,
            "title": observation.metadata["title"], "coordinate_space": "window_pixels",
            "matching_count": len(elements),
            "next_offset": offset+limit if offset+limit < len(elements) else None,
            "content_trust": "untrusted_observed_data",
            "elements": [{"id": element.id, "role": element.role, "text": element.text[:500],
                          "box": element.box, "enabled": element.enabled,
                          "actions": element.actions, "source": element.source,
                          "parent_id": element.parent_id, "child_count": child_counts[element.id],
                          **({"class_name": element.locator["rich_edit_class"]} if "rich_edit_class" in element.locator else {})}
                         for element in page]}
    scope = (hwnd, pid, backend.backend, region, actionable_only, offset, limit, parent_id)
    content = chromium_content(observation)
    if content is not None:
        view["web_content"] = content
    result = _versioned_view(scope, view, since_version)
    if content is not None:
        result["samples_this_call"] = samples
    return result


def find_controls(observation_id: str, query: str = "", role: str = "", root_id: str | None = None,
                  exact: bool = False, offset: int = 0, limit: int = 15) -> dict[str, Any]:
    """Search the captured tree by text and/or exact role, optionally within one subtree. No live read, activation or scroll."""
    if not (query or role) or len(query) > 512 or len(role) > 100:
        raise ValueError("text_or_role_required_within_limits")
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("invalid_pagination")
    _, obs = _cached_snapshot(observation_id)
    matches = find_matches(obs, query, role, root_id, exact)
    items = []
    for node in matches[offset:offset + limit]:
        text, start = preview_match(node.text or "", query)
        items.append({"id": node.id, "role": node.role, "text": text, "text_offset": start,
                      "box": node.box, "parent_id": node.parent_id, "enabled": node.enabled,
                      "actions": node.actions,
                      **({"class_name": node.locator["rich_edit_class"]} if "rich_edit_class" in node.locator else {})})
    return {"status": "matched" if matches else "no_match_in_snapshot", "observation_id": obs.id,
            "scope": "captured_subtree" if root_id else "captured_window", "matching_count": len(matches),
            "next_offset": offset + limit if offset + limit < len(matches) else None,
            "elements": items, "content_trust": "untrusted_observed_data"}


def read_element_text(observation_id: str, element_id: str, offset: int = 0, limit: int = 1500,
                      text_id: str | None = None) -> dict[str, Any]:
    """Read a bounded page of a web/document/edit element. Pass the returned text_id on later pages to keep one immutable reading."""
    if not 1 <= limit <= 4096 or offset < 0:
        raise ValueError("invalid_text_page")
    backend, obs = _cached_snapshot(observation_id)
    key = (obs.id, element_id)
    now = monotonic()
    for entry, cached in list(_text_reads.items()):
        if cached[0] <= now:
            del _text_reads[entry]
    cached = _text_reads.get(key)
    if text_id is not None and (cached is None or cached[1] != text_id):
        return {"status": "text_read_expired", "observation_id": obs.id}
    if cached is None:
        element = obs.element(element_id)
        try:
            value, source, truncated = backend.element_text(element, MAX_CAPTURED_TEXT)
        except ValueError as exc:
            if str(exc) != "text_pattern_or_value_unavailable" or element.role != "Document":
                return {"status": "unavailable", "reason": str(exc)}
            value, source, truncated = "", "observed_subtree_text", False
        if element.role == "Document" and not value:
            parts = []
            remaining = MAX_CAPTURED_TEXT
            for child in find_matches(obs, "", "Text", element.id, False):
                if not child.text:
                    continue
                part = ("\n" if parts else "") + child.text
                parts.append(part[:remaining])
                remaining -= len(parts[-1])
                if len(part) > len(parts[-1]):
                    truncated = True
                    break
            if parts:
                value, source = "".join(parts), "observed_subtree_text"
            elif source == "observed_subtree_text":
                return {"status": "unavailable", "reason": "no_accessible_document_text"}
        if len(_text_reads) >= 16:
            del _text_reads[next(iter(_text_reads))]
        cached = (_snapshots[obs.id][0], uuid4().hex, value, source, truncated)
        _text_reads[key] = cached
    _, token, value, source, truncated = cached
    return {"status": "observed", "observation_id": obs.id, "element_id": element_id, "text_id": token,
            "source": source, "capture_limit_reached": truncated, **text_page(value, offset, limit),
            "content_trust": "untrusted_observed_data"}


def _versioned_view(scope, view, since_version):
    now = monotonic()
    for version, (expires, _, _) in list(_view_versions.items()):
        if expires <= now:
            del _view_versions[version]
    previous = _view_versions.get(since_version)
    if len(_view_versions) >= 64:
        del _view_versions[next(iter(_view_versions))]
    version = uuid4().hex
    _view_versions[version] = (now+120, scope, view)
    if previous is None or previous[1] != scope:
        return {**view, "version": version, "mode": "baseline"}

    prior = previous[2]
    before = {element["id"]: element for element in prior["elements"]}
    after = {element["id"]: element for element in view["elements"]}
    result = {
        "mode": "delta", "base_version": since_version, "version": version,
        "observation_id": view["observation_id"],
        "upserted": [element for key, element in after.items() if before.get(key) != element],
        "removed_ids": [key for key in before if key not in after],
        "metadata_changes": {key: value for key, value in view.items()
                             if key not in {"elements", "observation_id"} and prior.get(key) != value},
    }
    if list(before) != list(after):
        result["element_order"] = list(after)
    return result


def wait_for_control_change(since_version: str, timeout_ms: int = 3000,
                            interval_ms: int = 500) -> dict[str, Any]:
    """Wait for a changed control page using the scope of a previous version."""
    if not 0 <= timeout_ms <= 10000 or not 250 <= interval_ms <= 2000:
        raise ValueError("invalid_wait_parameters")
    saved = _view_versions.get(since_version)
    if saved is None or saved[0] <= monotonic():
        return {"status": "resync_required"}
    _, scope, _ = saved
    hwnd, pid, provider, region, actionable_only, offset, limit, parent_id = scope
    deadline = monotonic() + timeout_ms / 1000
    while True:
        view = inspect_window(hwnd, pid, provider=provider, region=region,
                              actionable_only=actionable_only, offset=offset, limit=limit,
                              parent_id=parent_id, since_version=since_version)
        if view["mode"] == "baseline":
            return {"status": "resynchronized", "view": view}
        if (view["upserted"] or view["removed_ids"] or view["metadata_changes"]
                or "element_order" in view):
            return {"status": "changed", "view": view}
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"status": "timeout", "view": view}
        # Interim observations have never been issued to the caller.
        _snapshots.pop(view["observation_id"], None)
        _view_versions.pop(view["version"], None)
        sleep(min(interval_ms / 1000, remaining))

def act(observation_id: str, element_id: str, kind: str, value: str = "",
        since_version: str | None = None) -> dict[str, Any]:
    """Act on a single-use snapshot. Text readback supports deltas from the default actionable page."""
    import win32gui as gui

    saved = _snapshots.pop(observation_id, None)
    if saved is None or monotonic() >= saved[0]:
        return {"status": "blocked", "reason": "observation_expired_or_consumed"}
    _, backend, before = saved
    foreground = gui.GetForegroundWindow()
    try:
        fresh = backend.observe()
        element = fresh.element(element_id)
        if (fresh.fingerprint() != before.fingerprint()
                or not element.enabled or kind not in element.actions
                or gui.GetForegroundWindow() != foreground):
            return {"status": "blocked", "reason": "target_changed_or_unavailable",
                    "desktop": desktop_overview()}
    except Exception as exc:
        return {"status": "blocked", "reason": type(exc).__name__, "desktop": desktop_overview()}

    owned_before = {window["hwnd"] for window in desktop_overview(backend.pid)["windows"]
                    if window["owner"] == backend.hwnd} if kind == "invoke" else None
    try:
        backend.execute(Action(fresh.id, element_id, kind, value), fresh)
    except Exception as exc:
        return {"status": "unknown_outcome", "reason": type(exc).__name__}

    result = _action_result(foreground, backend.pid, 0.5 if kind == "invoke" else 0,
                            owner_hwnd=backend.hwnd if kind == "invoke" else None,
                            provider=backend.backend, owned_before=owned_before)
    if kind == "set_text" and result["foreground_hwnd"] == foreground:
        try:
            view = inspect_window(backend.hwnd, backend.pid, provider=backend.backend,
                                  actionable_only=True, since_version=since_version)
            _, _, observed = _snapshots[view["observation_id"]]
            updated = observed.element(element_id)
            result["window_observation"] = view
            result["text_readback"] = {"element_id": element_id, "matches_requested": updated.text == value}
        except Exception as exc:
            result["readback_error"] = type(exc).__name__
    return result


def wait_for_owned_window(owner_hwnd: int, pid: int, timeout_ms: int = 3000,
                          exclude_hwnds: list[int] | None = None,
                          class_name: str | None = None) -> dict[str, Any]:
    """Wait for a visible owned window, including dialogs that open in the background."""
    if not 0 <= timeout_ms <= 10000:
        raise ValueError("timeout_out_of_range")
    excluded = set(exclude_hwnds or ())
    deadline = monotonic() + timeout_ms / 1000
    while True:
        desktop = desktop_overview(pid)
        if not any(window["hwnd"] == owner_hwnd for window in desktop["windows"]):
            return {"status": "owner_unavailable"}
        dialog = next((window for window in desktop["windows"]
                       if window["owner"] == owner_hwnd and window["hwnd"] not in excluded
                       and not window["minimized"] and window["enabled"]
                       and (class_name is None or window["class_name"] == class_name)), None)
        if dialog is not None:
            result = {"status": "matched", "window": dialog, "foreground_hwnd": desktop["foreground_hwnd"]}
            try:
                result["observation"] = inspect_window(dialog["hwnd"], pid)
            except Exception as exc:
                result["observation_error"] = type(exc).__name__
            return result
        remaining = deadline - monotonic()
        if remaining <= 0:
            return {"status": "timeout", "foreground_hwnd": desktop["foreground_hwnd"]}
        sleep(min(0.05, remaining))

def wait_for_foreground_change(foreground_hwnd: int, pid: int,
                               timeout_ms: int = 3000, include_controls: bool = True) -> dict[str, Any]:
    """Wait for the foreground HWND to differ from a previously observed HWND."""
    if not 0 <= timeout_ms <= 10000:
        raise ValueError("timeout_out_of_range")
    result = _action_result(foreground_hwnd, pid, timeout_ms / 1000, include_controls=include_controls)
    result["status"] = "changed" if result["foreground_hwnd"] != foreground_hwnd else "timeout"
    return result


def _action_result(foreground: int, pid: int, timeout: float,
                   include_controls: bool = True, owner_hwnd: int | None = None,
                   provider: str = "uia", owned_before: set[int] | None = None) -> dict[str, Any]:
    import win32gui as gui

    deadline = monotonic() + timeout
    current = gui.GetForegroundWindow()
    desktop = None
    modal = None
    while True:
        if owner_hwnd and gui.IsWindow(owner_hwnd):
            owner_disabled = not gui.IsWindowEnabled(owner_hwnd)
            desktop = desktop_overview(pid)
            matches = [window for window in desktop["windows"]
                       if window["owner"] == owner_hwnd and window["enabled"]
                       and not window["minimized"] and window["title"]
                       and (owned_before is None or window["hwnd"] not in owned_before)
                       and (owner_disabled or window["class_name"] == "#32770")]
            modal = next((window for window in matches if window["hwnd"] == current), None)
            if modal is None and len(matches) == 1:
                modal = matches[0]
            if modal is not None:
                break
        remaining = deadline - monotonic()
        if current != foreground or remaining <= 0:
            break
        sleep(min(0.025, remaining))
        current = gui.GetForegroundWindow()

    result = {"status": "dispatched", "foreground_hwnd": current}
    if current != foreground or modal is not None:
        desktop = desktop_overview(pid)
        current = desktop["foreground_hwnd"]
        result.update(foreground_hwnd=current, desktop=desktop)
        if modal is not None:
            result["owned_modal"] = modal
        window = modal or next((w for w in desktop["windows"] if w["hwnd"] == current), None)
        if include_controls and window and window["pid"] == pid:
            try:
                key = ("owned_modal_observation" if modal and window["hwnd"] != current
                       else "foreground_observation")
                result[key] = inspect_window(window["hwnd"], pid, provider=provider, actionable_only=True)
            except Exception as exc:
                result["observation_error"] = type(exc).__name__
    return result


def _geometry(hwnd, pid):
    import ctypes
    import win32gui as gui
    import win32process as process

    user32 = ctypes.windll.user32
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    user32.GetDpiForWindow.argtypes = [ctypes.c_void_p]
    if (not gui.IsWindow(hwnd) or gui.GetForegroundWindow() != hwnd
            or gui.IsIconic(hwnd) or not gui.IsWindowEnabled(hwnd)
            or process.GetWindowThreadProcessId(hwnd)[1] != pid):
        raise ValueError("target_not_available_in_foreground")
    return gui.GetWindowRect(hwnd), user32.GetDpiForWindow(hwnd)


def _capture(hwnd, pid, rect):
    from PIL import ImageGrab

    geometry = _geometry(hwnd, pid)
    (left, top, right, bottom), _ = geometry
    x1, y1, x2, y2 = rect
    if not (0 <= x1 < x2 <= right-left and 0 <= y1 < y2 <= bottom-top):
        raise ValueError("region_outside_window")
    bounds = (left+x1, top+y1, left+x2, top+y2)
    frame = ImageGrab.grab(bbox=bounds, all_screens=True)
    if _geometry(hwnd, pid) != geometry:
        raise ValueError("target_geometry_changed")
    return frame, geometry, bounds


def capture_region(hwnd: int, pid: int, rect: tuple[int, int, int, int],
                   mode: str = "ocr",
                   language: Literal["auto", "zh-CN", "zh-TW", "en", "ru", "fr"] = "auto") -> list[TextContent | ImageContent]:
    """Read a foreground region in window-local pixels as OCR or PNG with a click token. For OCR, choose the text's language or use the launcher's language with auto."""
    if mode not in {"ocr", "image"}:
        raise ValueError("unsupported_capture_mode")
    if mode == "ocr" and language == "auto":
        from .i18n import preferred_language
        language = preferred_language()
    focus = keyboard_focus()
    frame, geometry, bounds = _capture(hwnd, pid, rect)
    if keyboard_focus() != focus:
        focus = None
    signature = sha256(frame.tobytes()).digest()
    now = monotonic()
    for key, record in list(_frames.items()):
        if record["expires"] <= now:
            del _frames[key]
    matching = next((record for record in _frames.values()
                     if record["signature"] == signature and record["bounds"] == bounds
                     and record["hwnd"] == hwnd and record["pid"] == pid and "words" in record
                     and record.get("ocr_language") == language), None)
    token = uuid4().hex
    record = dict(hwnd=hwnd, pid=pid, rect=rect, geometry=geometry, bounds=bounds,
                  signature=signature, expires=now+30, focus=focus)
    payload = dict(snapshot_id=token, screen_bounds=bounds, coordinate_space="region_pixels",
                   content_trust="untrusted_observed_data")
    payload["focus_hwnd"] = focus
    output = []
    if mode == "ocr":
        record["ocr_language"] = payload["ocr_language"] = language
        if matching is None:
            from .vision import RapidOCRDetector
            family = "ru" if language == "ru" else "multilingual"
            if family not in _ocr_detectors:
                _ocr_detectors[family] = RapidOCRDetector(language)
            with TemporaryDirectory() as directory:
                path = Path(directory) / "region.png"
                frame.save(path)
                words = [{"text": e.text, "box": e.box, "confidence": e.confidence}
                         for e in _ocr_detectors[family].detect(path)]
        else:
            words = matching["words"]
        record["words"] = payload["words"] = words
        payload["ocr_reused"] = matching is not None
    else:
        buffer = BytesIO()
        frame.save(buffer, format="PNG")
        output.append(ImageContent(type="image", mimeType="image/png",
                                   data=base64.b64encode(buffer.getvalue()).decode("ascii")))
    if len(_frames) >= 16:
        del _frames[next(iter(_frames))]
    _frames[token] = record
    return [TextContent(type="text", text=json.dumps(payload, ensure_ascii=False)), *output]


def click_at(snapshot_id: str, x: int, y: int) -> dict[str, Any]:
    """Click region-local pixels if the foreground, capture pixels and point owner still match."""
    import win32api as api
    import win32con as constants
    import win32gui as gui

    saved = _frames.pop(snapshot_id, None)
    if saved is None or monotonic() >= saved["expires"]:
        return {"status": "blocked", "reason": "snapshot_expired_or_consumed"}
    hwnd, pid = saved["hwnd"], saved["pid"]
    try:
        frame, geometry, (left, top, _, _) = _capture(hwnd, pid, saved["rect"])
        if geometry != saved["geometry"] or sha256(frame.tobytes()).digest() != saved["signature"]:
            raise ValueError("region_changed")
        if not (0 <= x < frame.width and 0 <= y < frame.height):
            raise ValueError("point_outside_region")
        point = left+x, top+y
        if gui.GetAncestor(gui.WindowFromPoint(point), 2) != hwnd:
            raise ValueError("point_occluded")
        if api.GetAsyncKeyState(constants.VK_LBUTTON) & 0x8000:
            raise ValueError("left_button_already_pressed")
        api.SetCursorPos(point)
        if (_geometry(hwnd, pid) != geometry or api.GetCursorPos() != point
                or gui.GetAncestor(gui.WindowFromPoint(point), 2) != hwnd):
            raise ValueError("point_changed")
    except Exception as exc:
        return {"status": "blocked", "reason": str(exc), "desktop": desktop_overview()}

    try:
        send_left_click()
    except Exception as exc:
        return {"status": "unknown_outcome", "reason": type(exc).__name__}
    return _action_result(hwnd, pid, 0.5, owner_hwnd=hwnd)

def type_at_focus(snapshot_id: str, text: str) -> dict[str, Any]:
    """Insert literal text when the captured foreground window, pixels and keyboard focus still match."""
    import win32api as api
    import win32con as constants
    import win32gui as gui

    if not 1 <= len(text) <= 2048 or any(not character.isprintable() for character in text):
        raise ValueError("printable_text_required")
    saved = _frames.pop(snapshot_id, None)
    if saved is None or monotonic() >= saved["expires"]:
        return {"status": "blocked", "reason": "snapshot_expired_or_consumed"}
    hwnd, pid, focus = saved["hwnd"], saved["pid"], saved["focus"]
    try:
        frame, geometry, _ = _capture(hwnd, pid, saved["rect"])
        if geometry != saved["geometry"] or sha256(frame.tobytes()).digest() != saved["signature"]:
            raise ValueError("region_changed")
        if not focus or gui.GetAncestor(focus, 2) != hwnd or keyboard_focus() != focus:
            raise ValueError("keyboard_focus_changed_or_unavailable")
        modifiers = (constants.VK_CONTROL, constants.VK_MENU, constants.VK_SHIFT,
                     constants.VK_LWIN, constants.VK_RWIN)
        if any(api.GetAsyncKeyState(key) & 0x8000 for key in modifiers):
            raise ValueError("modifier_already_pressed")
        if _geometry(hwnd, pid) != geometry or keyboard_focus() != focus:
            raise ValueError("keyboard_target_changed")
    except Exception as exc:
        return {"status": "blocked", "reason": str(exc), "desktop": desktop_overview()}
    try:
        send_unicode(text)
    except Exception as exc:
        return {"status": "unknown_outcome", "reason": type(exc).__name__}
    return _action_result(hwnd, pid, 0)

def create_server(*, read_only=False, selected_export=None, **settings):
    """Register an explicit read allowlist. Actions exist only on an enabled server."""
    from .document_reader import SelectedExport

    instance = FastMCP("windows-desktop", **settings)
    documents = selected_export if selected_export is not None else SelectedExport()
    for tool in (desktop_overview, inspect_window, find_controls, read_element_text, documents.read_export,
                 capture_region,
                 wait_for_control_change, wait_for_owned_window, wait_for_foreground_change,
                 inspect_output_file, wait_for_output_file):
        instance.add_tool(tool, annotations=ToolAnnotations(readOnlyHint=True),
                          structured_output=False if tool is capture_region else None)
    if not read_only:
        for tool in (act, click_at, type_at_focus):
            instance.add_tool(tool, annotations=ToolAnnotations(readOnlyHint=False))
    return instance


def reset_observations():
    _snapshots.clear()
    _frames.clear()
    _view_versions.clear()
    _text_reads.clear()


def warm_native_runtime():
    from importlib.util import find_spec

    if find_spec("rapidocr") is not None and find_spec("numpy") is not None:
        # Load the native NumPy extension before stdio starts its pipe-reader threads.
        __import__("numpy")


def run_stdio(read_only=False, document=None):
    from .document_reader import SelectedExport

    documents = SelectedExport()
    if document:
        documents.open(document)
    warm_native_runtime()
    create_server(read_only=read_only, selected_export=documents).run(transport="stdio")


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Windows Desktop Delta stdio MCP server")
    parser.add_argument("--read-only", action="store_true", help="Expose only read tools")
    parser.add_argument("--document", help="An exported HTML or DCWriter XML file to make available")
    args = parser.parse_args()
    run_stdio(args.read_only, args.document)


if __name__ == "__main__":
    main()
