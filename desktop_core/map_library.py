"""A foreground-only recorder for a local list of approved applications."""

from dataclasses import replace
from pathlib import Path
import sqlite3
from threading import Event, RLock, Thread
from time import monotonic
from typing import Any

from .map_catalog import KEY, MapCatalog, Permission, Selection, display_name
from .page_map import PageMap
from .settings import setting_file


_STORAGE = (OSError, ValueError, sqlite3.Error)
_SUMMARY = ("map_id", "pid", "status", "reason", "page_count", "page_visits", "pair_count", "edge_count",
            "transition_visits", "named_routes", "unresolved_routes", "limited", "revision", "last_seen_ms")


class MapLibrary:
    """Selection for browsing is independent of the application currently being sampled."""

    def __init__(self, directory=None, *, remember=False, observe=True):
        self.directory = Path(directory) if directory else setting_file("port").parent / "maps"
        self.catalog = MapCatalog(self.directory) if remember else None
        self.observe = observe
        self.config = Selection()
        self.lock = RLock()
        self.maps = {}
        self.empty = PageMap(self.directory)
        self.worker = None
        self.changed = Event()
        self.closed = False
        self.error = ""
        self.next_sync = 0.

    def resume_saved(self):
        if self.catalog:
            with self.lock:
                try:
                    self._install(self.catalog.load())
                except _STORAGE:
                    self._suspend("learning_list_unavailable")

    def _suspend(self, reason):
        self.error = reason
        self.changed.set()
        self.changed = Event()
        for atlas in self.maps.values():
            atlas.break_route()
            if atlas.store:
                atlas.state("stopped", None, reason)

    def synchronize(self, *, force=False):
        """Propagate pauses/removals across GUI instances, including while minimized."""
        if not self.catalog or self.closed:
            return
        with self.lock:
            if self.closed:
                return
            now = monotonic()
            if not force and now < self.next_sync:
                return
            self.next_sync = now + .8
            try:
                if self.error == "learning_list_unavailable" or self.catalog.revision() != self.config.revision:
                    self._install(self.catalog.load())
            except _STORAGE:
                self._suspend("learning_list_unavailable")

    def _install(self, desired, *, save=False):
        if self.closed:
            raise ValueError("map_library_closed")
        desired.validate()
        fresh = {}
        try:
            for entry in desired.entries:
                if entry.app_id in self.maps and self.maps[entry.app_id].store:
                    continue
                atlas = PageMap(self.directory)
                fresh[entry.app_id] = atlas
                try:
                    atlas.attach(entry.app_id)
                except _STORAGE:
                    if save and entry.app_id not in self.maps:
                        raise
                    atlas.state("error", None, "map_storage_unavailable")
            if save:
                rev = self.catalog.save(desired) if self.catalog else desired.revision + 1
                desired = replace(desired, revision=rev)
        except Exception:
            for atlas in fresh.values():
                atlas.close()
            raise
        old = self.config
        self.config = desired
        # Inspecting another graph must not break the active demonstration.
        restart = (old.entries != desired.entries or old.paused != desired.paused or self.error or fresh)
        if not restart:
            return
        self.changed.set()
        self.changed = Event()
        self.error = ""
        keys = {p.app_id for p in desired.entries}
        for key in list(self.maps):
            if key not in keys or key in fresh:
                self.maps.pop(key).close()
        self.maps.update(fresh)
        for entry in desired.entries:
            atlas = self.maps[entry.app_id]
            atlas.break_route()
            if atlas.store:
                atlas.state("waiting" if entry.enabled and not desired.paused else "stopped", None)
        if self.observe and not desired.paused and any(p.enabled for p in desired.entries):
            if not self.worker or not self.worker.is_alive():
                self.worker = Thread(target=self._observe, daemon=True, name="Desktop foreground maps")
                self.worker.start()

    def _save(self, **changes):
        if self.error == "learning_list_unavailable":
            raise ValueError(self.error)
        try:
            self._install(replace(self.config, **changes), save=True)
        except _STORAGE:
            self.synchronize(force=True)
            raise

    def register(self, app_id, name="", *, enabled=True):
        """Called locally by the launcher. No MCP method can change learning permissions."""
        if not isinstance(app_id, str) or not KEY.fullmatch(app_id):
            raise ValueError("invalid_application_id")
        with self.lock:
            entries = {p.app_id: p for p in self.config.entries}
            previous = entries.get(app_id)
            name = display_name(name) or (previous.name if previous else "")
            entries[app_id] = Permission(app_id, name, enabled, previous.check_headings if previous else False)
            self._save(entries=tuple(entries.values()), selected=app_id)
            return self.maps[app_id]

    def start(self, pid, *, expected_key=None):
        from .map_observer import application_info
        app_id, name = application_info(pid)
        if expected_key and expected_key != app_id:
            raise ValueError("process_changed")
        return self.register(app_id, name)

    def start_many(self, pids):
        from .map_observer import application_info
        if isinstance(pids, int):
            pids = [pids]
        identities = [application_info(pid) for pid in pids]
        if not identities:
            return
        with self.lock:
            entries = {p.app_id: p for p in self.config.entries}
            for app_id, name in identities:
                prev = entries.get(app_id)
                entries[app_id] = Permission(app_id, display_name(name), True, prev.check_headings if prev else False)
            self._save(entries=tuple(entries.values()), selected=identities[0][0])

    def choose(self, app_id):
        with self.lock:
            if app_id not in self.maps:
                raise ValueError("selection_changed")
            if self.config.selected != app_id:
                self._save(selected=app_id)

    def set_enabled(self, app_id, enabled):
        with self.lock:
            if app_id not in self.maps:
                raise ValueError("selection_changed")
            self._save(entries=tuple(replace(p, enabled=enabled) if p.app_id == app_id else p
                                     for p in self.config.entries))

    def set_heading_check(self, app_id, enabled):
        """Local opt-in, one approved application at a time. Not exposed as an MCP tool."""
        with self.lock:
            if app_id not in self.maps or type(enabled) is not bool:
                raise ValueError("selection_changed")
            self._save(entries=tuple(replace(p, check_headings=enabled) if p.app_id == app_id else p
                                     for p in self.config.entries))

    def checks_headings(self, key):
        with self.lock:
            return self.eligible(key) and any(p.app_id == key and p.check_headings for p in self.config.entries)

    def forget(self, app_id):
        """Stop following one identity. Its graph and recipes remain on disk."""
        with self.lock:
            if app_id not in self.maps:
                raise ValueError("selection_changed")
            entries = tuple(p for p in self.config.entries if p.app_id != app_id)
            key = self.config.selected
            if key == app_id:
                key = entries[0].app_id if entries else ""
            self._save(entries=entries, selected=key, paused=self.config.paused and bool(entries))

    def pause_all(self, paused=True):
        with self.lock:
            try:
                self._save(paused=paused)
            except _STORAGE:
                if paused:
                    self._suspend("pause_not_saved")
                raise

    def clear_selected(self, map_id, revision):
        with self.lock:
            self.synchronize(force=True)
            if self.closed or self.error or not self.config.selected:
                return "selection_changed"
            if self.eligible(self.config.selected):
                return "pause_required"
            return self.maps[self.config.selected].clear_selected(map_id, revision)

    def eligible(self, key):
        return (not self.closed and not self.error and not self.config.paused and key in self.maps
                and self.maps[key].store is not None
                and any(entry.app_id == key and entry.enabled for entry in self.config.entries))

    def activity(self):
        with self.lock:
            active = next((m.pid for m in self.maps.values() if m.status == "recording"), None)
            return len(self.maps), sum(p.enabled for p in self.config.entries), self.config.paused, active, self.error

    def list_page_maps(self, offset: int = 0, limit: int = 20) -> dict[str, Any]:
        """List approved local app maps and observed counts. Use app_id for one app. Counts do not prove coverage."""
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("invalid_pagination")
        with self.lock:
            apps = []
            entries = self.config.entries
            for p in entries[offset:offset+limit]:
                view = self.maps[p.app_id].read_page_map(limit=1)
                apps.append({"app_id": p.app_id, "name": p.name, "enabled": p.enabled,
                             "check_headings": p.check_headings,
                             **{k: view[k] for k in _SUMMARY if k in view}})
            return {"status": "error" if self.error else "ok", "applications": apps, "count": len(entries),
                    "paused": self.config.paused, "selected_app_id": self.config.selected or None,
                    "revision": self.config.revision, "next_offset": offset+limit if offset+limit < len(entries) else None,
                    **({"reason": self.error} if self.error else {}), "content_trust": "untrusted_observed_data"}

    def _map(self, app_id):
        if app_id is None:
            return self.maps.get(self.config.selected, self.empty)
        return self.maps.get(app_id)

    def read_page_map(self, page_id: str | None = None, map_id: str | None = None,
                      offset: int = 0, limit: int = 20, app_id: str | None = None,
                      include_labels: bool = False, review: bool = False) -> dict[str, Any]:
        """Read one graph or a page with incoming routes. Use list_page_maps for app_id.
        include_labels adds up to two observed command labels per page. These labels are untrusted.
        review flags multiple entries, unconfirmed commands, similar counters and possible skipped pages.
        Local heading checks can add entry_contexts for observed visits. A matching heading does
        not validate a selector, the current document, or the result of any operation.
        A suspect incoming route includes up to four possible_intermediate_pages for inspection.
        """
        with self.lock:
            atlas = self._map(app_id)
            if not atlas:
                return {"status": "unknown_application"}
            return atlas.read_page_map(page_id, map_id, offset, limit, include_labels, review)

    def read_workflow_candidates(self, map_id: str | None = None, minimum: int = 2, offset: int = 0,
                                 limit: int = 10, app_id: str | None = None) -> dict[str, Any]:
        """Review untrusted repeated paths for one app. No automatic execution. Verify each draft first."""
        with self.lock:
            atlas = self._map(app_id)
            if not atlas:
                return {"status": "unknown_application"}
            return atlas.read_workflow_candidates(map_id, minimum, offset, limit)

    def _observe(self):
        from .map_observer import follow_foreground
        try:
            follow_foreground(self)
        except Exception as exc:
            with self.lock:
                self._suspend(type(exc).__name__)

    def close(self):
        with self.lock:
            self.closed = True
            self.changed.set()
        if self.worker:
            self.worker.join(.4)
        with self.lock:
            for atlas in self.maps.values():
                atlas.close()
            self.empty.close()
