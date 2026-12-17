"""Select a freshly available command using strong transitions recorded for this application."""

from contextlib import closing
from dataclasses import dataclass
import json
import re
import sqlite3
from threading import Lock

from .recipe_desktop import Dispatch, Review, accessible_name, page_changed, resolve
from .settings import setting_file


def _name(text):
    return text.split("\t", 1)[0].strip().casefold()


def _evidence(app_id, source, routes):
    if not re.fullmatch(r"[0-9a-f]{64}", app_id):
        raise Review("application_mismatch")
    path = setting_file("port").parent / "maps" / (app_id + ".sqlite3")
    if not path.is_file():
        return {}
    grouped = {}
    try:
        with closing(
            sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=1)
        ) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (1, 2):
                raise Review("route_map_unavailable")
            rows = db.execute(
                """SELECT dest,evidence,via FROM edges WHERE src=? AND visits>0
                AND evidence IN ('menu_observed','pointer_observed','invoke_observed')""",
                (source,),
            )
            for dest, signal, serialized in rows:
                via = json.loads(serialized)
                if not isinstance(via, dict) or _name(via.get("name", "")) != _name(
                    routes.command_name
                ):
                    continue
                if (via.get("role"), via.get("container"), signal) == (
                    "MenuItem",
                    "MenuBar",
                    "menu_observed",
                ):
                    kind = "menu"
                elif (via.get("role"), via.get("container")) == (
                    "Button",
                    "ToolBar",
                ) and signal != "menu_observed":
                    kind = "toolbar"
                else:
                    continue
                grouped.setdefault(kind, set()).add(
                    (dest, str(via.get("automation_id", "")))
                )
    except (OSError, sqlite3.Error, ValueError, AttributeError) as exc:
        raise Review("route_map_unavailable") from exc
    return grouped


@dataclass(frozen=True)
class _MenuItem:
    path: tuple
    command_id: int
    enabled: bool


def _require_owner(hwnd, desktop):
    import win32con as w
    import win32event
    import win32gui as g
    import win32process

    if (
        win32event.WaitForSingleObject(desktop.handle, 0) != w.WAIT_TIMEOUT
        or not g.IsWindow(hwnd)
        or win32process.GetWindowThreadProcessId(hwnd)[1] != desktop.pid
        or g.GetAncestor(hwnd, w.GA_ROOT) != hwnd
        or g.GetForegroundWindow() != hwnd
        or not g.IsWindowEnabled(hwnd)
        or not g.IsWindowVisible(hwnd)
        or g.IsIconic(hwnd)
    ):
        raise Review("route_owner_changed")


def _menu_items(hwnd):
    import win32con as w
    import win32gui as g
    import win32gui_struct as structs

    result = []
    visited = set()
    count = 0

    def walk(menu, parents, enabled):
        nonlocal count
        if menu in visited or len(parents) >= 16:
            raise Review("menu_structure_unavailable")
        visited.add(menu)
        size = g.GetMenuItemCount(menu)
        if size < 0 or count + size > 4096:
            raise Review("menu_structure_unavailable")
        count += size
        info = structs.EmptyMENUINFO(w.MIM_STYLE)
        g.GetMenuInfo(menu, info)
        notify_by_position = structs.UnpackMENUINFO(info).dwStyle & w.MNS_NOTIFYBYPOS
        for pos in range(size):
            buffer, keep_alive = structs.EmptyMENUITEMINFO(
                w.MIIM_STATE | w.MIIM_SUBMENU | w.MIIM_STRING | w.MIIM_ID | w.MIIM_FTYPE
            )
            g.GetMenuItemInfo(menu, pos, True, buffer)
            item = structs.UnpackMENUITEMINFO(buffer)
            # The recorder removes Windows mnemonic markers and tab-separated shortcut text.
            caption = _name((item.text or "").replace("&", ""))
            path = parents + ((menu, pos, caption),)
            usable = enabled and not (item.fState & (w.MF_GRAYED | w.MF_DISABLED))
            if item.hSubMenu:
                walk(item.hSubMenu, path, usable)
            elif not item.fType & w.MF_SEPARATOR:
                result.append(
                    _MenuItem(path, item.wID, bool(usable and not notify_by_position))
                )

    root = g.GetMenu(hwnd)
    if root:
        walk(root, (), True)
    return result


def _menu_target(hwnd, name, recorded_id):
    all_items = _menu_items(hwnd)
    matches = [item for item in all_items if item.path[-1][2] == _name(name)]
    if len(matches) > 1:
        raise Review("ambiguous_menu_command", len(matches))
    if not matches:
        return None
    item = matches[0]
    if not (0 < item.command_id < 65536 and str(item.command_id) == recorded_id):
        raise Review("menu_command_changed")
    if sum(other.command_id == item.command_id for other in all_items) != 1:
        raise Review("ambiguous_menu_command_id")
    return item if item.enabled else None


def _toolbar_target(observation, step, recorded_id, page_id):
    node = resolve(
        observation.elements,
        step.target,
        provider="uia",
        expected_page_id=page_id,
        current_page_id=page_id,
    )
    if not node or not node.enabled or "invoke" not in node.actions:
        return None
    if _name(accessible_name(node)) != _name(step.routes.command_name) or (
        recorded_id and str(node.locator.get("automation_id", "")) != recorded_id
    ):
        raise Review("toolbar_command_changed")
    nodes = {item.id: item for item in observation.elements}
    parent = nodes.get(node.parent_id)
    seen = {node.id}
    while parent and parent.id not in seen:
        if parent.role == "ToolBar":
            return node
        seen.add(parent.id)
        parent = nodes.get(parent.parent_id)
    raise Review("toolbar_container_changed")


def _pick(desktop, hwnd, step, app_id, timeout, kinds, allowed):
    if desktop.app_id != app_id:
        raise Review("application_mismatch")
    _require_owner(hwnd, desktop)
    _, observation, page_id = desktop.snapshot(hwnd, "uia", timeout)
    if page_id not in step.routes.source_pages:
        raise page_changed(
            observation,
            step.target,
            "uia",
            getattr(step, "page_id", step.routes.source_pages[0]),
            page_id,
            sources=step.routes.source_pages,
        )
    evidence = _evidence(app_id, page_id, step.routes)
    permitted = {kind for kind in kinds if allowed is None or allowed(page_id, kind)}
    # Preserve declaration order within each group. Inspect untried routes only to
    # distinguish a missing route from a usable route that still needs a trial.
    for kind in sorted(kinds, key=lambda name: name not in permitted):
        entries = evidence.get(kind, set())
        if not any(dest == step.routes.dest_page_id for dest, _ in entries):
            continue
        if len(entries) != 1:
            raise Review("ambiguous_route_evidence", len(entries))
        _, recorded_id = next(iter(entries))
        if kind == "toolbar":
            target = _toolbar_target(observation, step, recorded_id, page_id)
        elif kind == "menu":
            target = _menu_target(hwnd, step.routes.command_name, recorded_id)
        else:
            raise Review("unknown_route_kind")
        if target is not None:
            if kind not in permitted:
                raise Review("route_not_verified")
            return kind, page_id, observation, target
    raise Review("route_unavailable")


class _Route:
    def __init__(self, kind, page_id, perform):
        self.kind, self.page_id = kind, page_id
        self._perform, self._lock = perform, Lock()

    def dispatch(self):
        with self._lock:
            perform = self._perform
            self._perform = None
        if perform is None:
            raise Review("route_already_consumed")
        return perform()


def choose_route(desktop, hwnd, step, app_id, timeout, *, allowed=None, exclude=(), guard=None):
    """Prepare one observed route. Dispatch rechecks the same route and never changes command after sending."""
    kinds = [kind for kind in step.routes.order if kind not in exclude]
    kind, page_id, _, original = _pick(
        desktop, hwnd, step, app_id, timeout, kinds, allowed
    )

    def perform():
        _, current_page, observation, target = _pick(
            desktop, hwnd, step, app_id, timeout, [kind], allowed
        )
        if current_page != page_id:
            raise Review("route_changed_before_action")
        if guard:
            guard(observation, current_page)
        if kind == "toolbar":
            if original.id != target.id:
                raise Review("route_changed_before_action")
            return desktop.dispatch(
                hwnd,
                observation,
                target,
                "invoke",
                "",
                timeout,
                "uia",
                "foreground_click",
            )
        if original != target:
            raise Review("menu_changed_before_action")
        import win32con as w
        import win32gui as g

        _require_owner(hwnd, desktop)
        if hasattr(desktop, "check_active"):
            desktop.check_active()
        ticket = Dispatch()
        try:
            g.PostMessage(hwnd, w.WM_COMMAND, target.command_id, 0)
        except Exception as exc:
            ticket.error = type(exc).__name__
        finally:
            ticket.done.set()
        return ticket

    return _Route(kind, page_id, perform)
