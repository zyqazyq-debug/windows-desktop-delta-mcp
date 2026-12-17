"""Learn the selected application's navigation graph through ordinary Windows accessibility."""
from collections import Counter
from pathlib import Path
import re
import sqlite3
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

from .entry_context import entry_context
from .map_store import MapStore
from .models import digest
from .settings import read_setting, setting_file, write_setting
from .workflow_learning import SequenceObserver


FIELD_ROLES = {"Button", "CheckBox", "ComboBox", "Document", "Edit", "List", "MenuBar", "MenuItem",
               "RadioButton", "Slider", "Spinner", "Tab", "TabItem", "Table", "ToolBar", "Tree"}
COMMAND_ROLES = {"Button", "CheckBox", "MenuItem", "RadioButton", "TabItem"}
DATA_CONTAINERS = {"Document", "DataItem", "DataGrid", "Table", "List", "ListItem", "Tree", "TreeItem", "ComboBox"}
FILE_FIELDS = {"1", "2", "1001", "1136", "1148", "FileNameControlHost", "FileTypeControlHost"}


def structure(observation):
    fields = Counter()
    handles = {}
    nodes = {n.id: n for n in observation.elements}
    file_picker = observation.metadata.get("window_class") == "#32770" and any(
        n.locator.get("automation_id") in {"FileNameControlHost", "1148"} for n in nodes.values())
    for node in nodes.values():
        if node.role not in FIELD_ROLES or node.locator.get("protected"):
            continue
        automation_id = str(node.locator.get("automation_id") or "")[:100]
        if file_picker and automation_id not in FILE_FIELDS:
            continue
        parent = nodes.get(node.parent_id)
        seen = {node.id}
        while (parent and parent.id not in seen and parent.role not in DATA_CONTAINERS
               and not parent.locator.get("protected")):
            seen.add(parent.id)
            parent = nodes.get(parent.parent_id)
        if parent and (parent.locator.get("protected") or parent.id in seen
                       or (parent.role in DATA_CONTAINERS and not file_picker)):
            continue
        label = ""
        if node.role in COMMAND_ROLES and node.text_source == "control_name":
            label = node.text
        elif node.role in {"Edit", "ComboBox"} and not file_picker:
            label = node.locator.get("name", "")
        field = (node.role, automation_id, label[:100])
        fields[field] += 1
        if node.locator.get("handle") and node.role in COMMAND_ROLES | {"MenuBar", "ToolBar"}:
            handles[node.locator["handle"]] = field
    return sorted(fields.items()), handles


def field_info(key):
    role, automation_id, label = key[:3]
    return {"role": role, **({"automation_id": automation_id} if automation_id else {}),
            **({"name": label} if label else {}), **({"container": key[3]} if len(key) > 3 else {})}


def page_identity(window_class, owned, fields):
    if window_class.startswith("WindowsForms") and ".app." in window_class:
        window_class = window_class.split(".app.", 1)[0]
    elif window_class.startswith("HwndWrapper["):
        window_class = "HwndWrapper"
    return window_class, digest([window_class, bool(owned), fields])[:24]


class PageMap:
    def __init__(self, directory=None, remember=False):
        self.directory = Path(directory) if directory is not None else setting_file("port").parent / "maps"
        self.remember = remember
        self.lock = Lock()
        self.stop_event = Event()
        self.thread = None
        self.store = None
        self.closing = False
        self._reset(None)

    def _reset(self, pid):
        self.pid, self.app_id, self.previous = pid, None, None
        self.arrival = ""
        self.sequences = SequenceObserver()
        self.map_id = uuid4().hex
        self.status, self.reason = "not_started", ""
        self.revision = self.restored_pages = 0

    def _start(self, pid, app_id=None):
        with self.lock:
            if self.thread and self.thread.is_alive():
                raise ValueError("map_already_running")
            if self.store is not None:
                self.store.close()
            self.store = None
            self.closing = False
            self._reset(pid)
            self.status = "starting"
            self.stop_event = Event()
            self.thread = Thread(target=self._watch, args=(pid, app_id, self.stop_event),
                                 name="Desktop page map", daemon=True)
            self.thread.start()

    def start(self, pid):
        if not isinstance(pid, int) or pid <= 0:
            raise ValueError("positive_process_id_required")
        self._start(pid)

    def resume_saved(self):
        key = read_setting("map-application") if self.remember else ""
        if re.fullmatch("[0-9a-f]{64}", key):
            self._start(None, key)
        elif self.remember:
            paused = read_setting("map-paused")
            if re.fullmatch("[0-9a-f]{64}", paused) and (self.directory / (paused + ".sqlite3")).is_file():
                try:
                    self.attach(paused)
                    self.state("stopped", None)
                except (OSError, sqlite3.Error, ValueError):
                    self.state("error", None, "map_storage_unavailable")

    def resume(self):
        key = self.app_id
        if not key:
            raise ValueError("no_selected_application")
        self._start(None, key)

    def clear_selected(self, map_id, revision):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return "pause_required"
            if (not self.store or not self.app_id or self.map_id != map_id
                    or not self.store.clear(revision - self.revision)):
                return "selection_changed"
            self.sequences.clear()
            self.arrival = ""
            self.previous = None
            self.restored_pages = 0
            self.revision += 1
            self.map_id = uuid4().hex
            return "cleared"

    def stop(self, *, shutdown=False):
        with self.lock:
            if self.remember and not shutdown:
                if not write_setting("map-application", ""):
                    self.reason = "map_preference_unavailable"
                if self.app_id:
                    write_setting("map-paused", self.app_id)
            if self.thread and self.thread.is_alive():
                self.stop_event.set()
                self.status = "stopping"
                self.revision += 1
            self.sequences.clear()
            self.arrival = ""

    def attach(self, app_id):
        if not re.fullmatch("[0-9a-f]{64}", app_id):
            raise ValueError("invalid_application_id")
        self.directory.mkdir(parents=True, exist_ok=True)
        opened = MapStore(self.directory / (app_id + ".sqlite3"))
        try:
            restored_pages = opened.read(None, 0, 1)["page_count"]
        except Exception:
            opened.close()
            raise
        with self.lock:
            if self.store is not None:
                self.store.close()
            if self.app_id is not None and self.app_id != app_id:
                self.map_id = uuid4().hex
            self.store = opened
            self.app_id, self.previous = app_id, None
            self.sequences.clear()
            self.arrival = ""
            self.restored_pages = restored_pages
            self.revision += 1

    def close(self):
        self.stop(shutdown=True)
        with self.lock:
            self.closing = True
        if self.thread and self.thread.is_alive():
            self.thread.join(.25)
        with self.lock:
            if self.store is not None and not (self.thread and self.thread.is_alive()):
                self.store.close()
                self.store = None

    def state(self, status, pid, reason=""):
        with self.lock:
            if (status, pid, reason) != (self.status, self.pid, self.reason):
                self.status, self.pid, self.reason = status, pid, reason
                self.revision += 1

    def break_route(self):
        with self.lock:
            self.previous = None
            self.sequences.clear()
            self.arrival = ""

    def update(self, window_class, owned, fields, entry=None, *, hwnd=None, observation=None):
        window_class, page_id = page_identity(window_class, owned, fields)
        with self.lock:
            evidence, key = entry or ("window_sequence", None)
            via = field_info(key) if key else None
            patterns = self.sequences.sample(hwnd, owned, observation, fields, page_id, evidence, via)
            if page_id == self.previous:
                return False
            items = [{**field_info(field), "count": count} for field, count in fields]
            if self.store is None:
                self.store = MapStore()
            arrival = entry_context(page_id, self.previous, evidence, via, observation)
            recorded = self.store.visit(page_id, window_class, bool(owned), items, self.previous, evidence, via, patterns,
                                        source_entry=self.arrival, target_entry=arrival)
            self.arrival = arrival if recorded else ""
            self.previous = page_id if recorded else None
            if not recorded:
                self.sequences.clear()
            return recorded

    def read_workflow_candidates(self, map_id: str | None = None, minimum: int = 2,
                                 offset: int = 0, limit: int = 10) -> dict[str, Any]:
        """Inspect repeated navigation sequences on the selected app. Drafts are untrusted and never auto-run.

        Review each suggested input and postcondition. Validate a chosen path explicitly with verify_recipe.
        """
        if minimum < 2 or offset < 0 or not 1 <= limit <= 25:
            raise ValueError("invalid_candidate_query")
        with self.lock:
            if map_id is not None and map_id != self.map_id:
                return {"status": "selection_changed"}
            if self.store is None or not self.app_id:
                return {"status": "no_application", "count": 0, "candidates": [], "next_offset": None}
            data = self.store.candidates(self.app_id, minimum, offset, limit)
            return {"status": "ok", "map_id": self.map_id, "app_id": self.app_id,
                    "content_trust": "untrusted_observed_data", **data}

    def read_page_map(self, page_id: str | None = None, map_id: str | None = None,
                      offset: int = 0, limit: int = 20, include_labels: bool = False,
                      review: bool = False) -> dict[str, Any]:
        """Read the selected application's locally saved page graph, fields and observed incoming routes."""
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("invalid_pagination")
        with self.lock:
            if map_id is not None and map_id != self.map_id:
                return {"status": "selection_changed"}
            info = {"revision": 0, "limited": False, "pages": [], "page_count": 0, "edge_count": 0, "next_offset": None}
            if self.store is None and page_id is not None:
                info["status"] = "page_missing"
            if self.store is not None:
                try:
                    info = self.store.read(page_id, offset, limit, include_labels, review)
                except (sqlite3.Error, ValueError):
                    info.update(status="error", reason="map_storage_unavailable")
            return {"status": self.status, "map_id": self.map_id, "pid": self.pid, "app_id": self.app_id,
                    "storage": "local" if self.app_id else "unselected", "restored_pages": self.restored_pages,
                    **({"reason": self.reason} if self.reason else {}), **info,
                    "revision": self.revision + info["revision"], "content_trust": "untrusted_observed_data"}

    def _watch(self, pid, app_id, stop):
        import pythoncom
        import pywintypes
        import win32event
        import win32con
        import win32gui
        import win32process
        from .map_observer import open_process, application_key, record_process

        handle = None
        initialized = False
        try:
            pythoncom.CoInitialize()
            initialized = True
            if pid is not None:
                handle = open_process(pid)
                app_id = application_key(handle)
            self.attach(app_id)
            with self.lock:
                if self.remember and not stop.is_set() and not write_setting("map-application", app_id):
                    raise OSError("map_preference_unavailable")
            while not stop.is_set():
                if handle is not None:
                    self.state("recording", pid)
                    record_process(self, handle, pid, stop)
                    handle.Close()
                    handle = None
                self.break_route()
                if stop.is_set():
                    break
                self.state("waiting", None)
                # Only look at the foreground executable identity while waiting for a relaunch.
                hwnd = win32gui.GetForegroundWindow()
                if hwnd:
                    candidate = None
                    try:
                        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
                        candidate = open_process(pid)
                        if (application_key(candidate) == app_id and
                                win32event.WaitForSingleObject(candidate, 0) == win32con.WAIT_TIMEOUT):
                            handle, candidate = candidate, None
                    except (OSError, pywintypes.error):
                        pass
                    finally:
                        if candidate is not None:
                            candidate.Close()
                if handle is None:
                    stop.wait(.4)
            self.state("stopped", None)
        except Exception as exc:
            self.state("error", None, str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
        finally:
            if handle is not None:
                handle.Close()
            self.break_route()
            if initialized:
                pythoncom.CoUninitialize()
            with self.lock:
                if self.closing and self.store is not None:
                    self.store.close()
                    self.store = None
