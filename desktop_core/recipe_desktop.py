"""Bind declarative selectors to a freshly observed Windows process and its owned dialogs."""

from contextlib import contextmanager
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic, sleep
from typing import Any

from .map_observer import application_key, open_process
from .models import Action, digest
from .page_map import COMMAND_ROLES, DATA_CONTAINERS, page_identity, structure
from .recipe_spec import Provider
from .windows import WindowsBackend


# A provider can stall both a UIA call and the release of its COM proxies.
# Bound outstanding work and keep the recipe coordinator free of native wrappers.
_read_slots = BoundedSemaphore(16)
_action_slots = BoundedSemaphore(16)
_DATA_SCOPES = DATA_CONTAINERS | {"Edit"}
_STRUCTURAL_LABELS = COMMAND_ROLES | {
    "ToolBar",
    "MenuBar",
    "Group",
    "GroupBox",
    "Pane",
    "Panel",
    "Tab",
}


class Review(Exception):
    def __init__(self, reason, count=None, *, evidence=None):
        super().__init__(reason)
        self.reason, self.count = reason, count
        self.evidence = evidence


def accessible_name(node):
    if "name" in node.locator:
        return node.locator["name"]
    return (
        node.text
        if node.text_source == "control_name"
        and node.role not in {"Edit", "ComboBox", "Document"}
        else ""
    )


def confirmed_value(node):
    """A provider's accessible label is not evidence of an editable control's current value."""
    if node.text_conflicts:
        raise Review("conflicting_values")
    if node.role in {"Edit", "ComboBox", "Document"} and node.text_source == "control_name":
        raise Review("field_value_unavailable")
    return node.text


def matches(node, selector):
    return (
        node.role == selector.role
        and not node.locator.get("protected")
        and (
            selector.name is None
            or accessible_name(node).casefold() == selector.name.casefold()
        )
        and (
            selector.automation_id is None
            or node.locator.get("automation_id") == selector.automation_id
        )
    )


def _matching_nodes(nodes, selector):
    candidates = [n for n in nodes if matches(n, selector)]
    if selector.within:
        by_id = {n.id: n for n in nodes}

        def below(node):
            visited = {node.id}
            parent = by_id.get(node.parent_id)
            while parent and parent.id not in visited:
                if matches(parent, selector.within):
                    return True
                visited.add(parent.id)
                parent = by_id.get(parent.parent_id)
            return False

        candidates = [node for node in candidates if below(node)]
    return candidates


def _structure_only(node, by_id):
    """Keep record values, window titles and protected subtrees out of durable diagnostics."""
    result = {"role": node.role}
    current = node
    visited = set()
    while current is not None:
        if (
            current.id in visited
            or current.locator.get("protected")
            or current.role in _DATA_SCOPES
        ):
            return result
        visited.add(current.id)
        current = by_id.get(current.parent_id)
    if node.role not in _STRUCTURAL_LABELS:
        return result
    for key, value in (
        ("name", accessible_name(node)),
        ("automation_id", node.locator.get("automation_id")),
    ):
        if isinstance(value, str) and 0 < len(value) <= 160 and value.isprintable():
            result[key] = value
    return result


def selector_review(
    reason,
    nodes,
    selector,
    provider,
    expected_page_id,
    current_page_id,
    *,
    candidates=None,
):
    if candidates is None:
        candidates = _matching_nodes(nodes, selector)
    by_id = {node.id: node for node in nodes}
    summaries = []
    for node in candidates[:8]:
        summary = _structure_only(node, by_id)
        parent = by_id.get(node.parent_id)
        summary["parent"] = (
            _structure_only(parent, by_id) if parent and parent.id != node.id else None
        )
        summaries.append(summary)
    return Review(
        reason,
        len(candidates),
        evidence={
            "selector": selector.model_dump(exclude_none=True),
            "provider": provider,
            "expected_page_id": expected_page_id,
            "current_page_id": current_page_id,
            "matching_count": len(candidates),
            "candidates": summaries,
            "truncated": len(summaries) < len(candidates),
            "content_trust": "untrusted_observed_data",
        },
    )


def page_changed(
    observation, selector, provider, expected_page, current_page, *, sources=None
):
    if observation is None or selector is None:
        return Review("page_changed")
    exc = selector_review(
        "page_changed",
        observation.elements,
        selector,
        provider,
        expected_page,
        current_page,
    )
    if sources and len(sources) > 1:
        exc.evidence["expected_page_ids"] = list(sources)
    return exc


def protected_ancestor(node, by_id):
    visited = set()
    while node is not None:
        if node.id in visited or node.locator.get("protected"):
            return True
        visited.add(node.id)
        node = by_id.get(node.parent_id)
    return False


def resolve(
    nodes, selector, *, provider=None, expected_page_id=None, current_page_id=None
):
    candidates = _matching_nodes(nodes, selector)
    if len(candidates) > 1:
        if provider is not None:
            raise selector_review(
                "ambiguous_control",
                nodes,
                selector,
                provider,
                expected_page_id,
                current_page_id,
                candidates=candidates,
            )
        raise Review("ambiguous_control", len(candidates))
    if candidates and protected_ancestor(candidates[0], {n.id: n for n in nodes}):
        raise Review("protected_control")
    return candidates[0] if candidates else None


@contextmanager
def application_lock(app_id):
    import win32event
    from .recipe_activity import lock_name

    mutex = win32event.CreateMutex(None, False, lock_name(app_id))
    try:
        acquired = win32event.WaitForSingleObject(mutex, 0) in (0, 0x80)
        try:
            yield acquired
        finally:
            if acquired:
                win32event.ReleaseMutex(mutex)
    finally:
        mutex.Close()


@contextmanager
def native_session(pid):
    import pythoncom

    try:
        pythoncom.CoInitializeEx(pythoncom.COINIT_MULTITHREADED)
    except pythoncom.com_error as exc:
        if exc.hresult != -2147417850:  # RPC_E_CHANGED_MODE: existing STA caller.
            raise
        pythoncom.CoInitialize()
    try:
        handle = open_process(pid)
        try:
            yield DesktopSession(pid, handle)
        finally:
            handle.Close()
    finally:
        pythoncom.CoUninitialize()


class Dispatch:
    def __init__(self):
        self.done = Event()
        self.error = None

    @property
    def returned(self):
        return self.done.is_set() and self.error is None


class DesktopSession:
    stop_event = None

    def check_active(self):
        if self.stop_event is not None and self.stop_event.is_set():
            raise Review("service_stopped")

    def __init__(self, pid, handle):
        self.pid, self.handle, self.app_id = pid, handle, application_key(handle)

    def _snapshot_local(self, hwnd, provider, backend):
        import win32con
        import win32event
        import win32gui
        import win32process

        if (
            win32event.WaitForSingleObject(self.handle, 0) != win32con.WAIT_TIMEOUT
            or not win32gui.IsWindow(hwnd)
            or win32process.GetWindowThreadProcessId(hwnd)[1] != self.pid
            or win32gui.GetAncestor(hwnd, win32con.GA_ROOT) != hwnd
        ):
            raise Review("target_window_unavailable")
        try:
            observation = backend.observe()
        except Exception:
            raise Review("provider_not_ready") from None
        owned = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
        fields, _ = structure(observation)
        _, page_id = page_identity(observation.metadata["window_class"], owned, fields)
        return (
            hwnd,
            observation,
            page_id if provider == "uia" else digest([provider, page_id])[:24],
        )

    def snapshot(self, hwnd, provider="uia", timeout=3):
        if not _read_slots.acquire(blocking=False):
            raise Review("provider_busy")
        done = Event()
        result, error = [], []

        def read():
            try:
                with native_session(self.pid) as local:
                    if local.app_id != self.app_id:
                        raise Review("application_mismatch")
                    # Publish plain data before releasing wrappers. A modal provider may
                    # block in COM teardown even after its observation has succeeded.
                    backend = WindowsBackend(
                        hwnd, self.pid, Path("."), backend=provider, screenshots=False
                    )
                    result.append(local._snapshot_local(hwnd, provider, backend))
                    done.set()
                    del backend
            except Exception as exc:
                error.append(
                    exc.reason
                    if isinstance(exc, Review)
                    else "target_window_unavailable"
                )
            finally:
                done.set()
                _read_slots.release()

        try:
            Thread(target=read, name="Recipe observation", daemon=True).start()
        except RuntimeError:
            _read_slots.release()
            raise Review("provider_busy") from None
        if not done.wait(max(0.2, timeout)):
            raise Review("provider_read_timeout")
        if error:
            raise Review(error[0])
        return result[0]

    def stable_snapshot(self, hwnd, provider, timeout=3.0):
        previous = None
        deadline = monotonic() + timeout
        while True:
            try:
                view = self.snapshot(hwnd, provider, deadline - monotonic())
                if previous == view[2]:
                    return view
                previous = view[2]
            except Review as exc:
                if exc.reason != "provider_not_ready":
                    raise
                previous = None
            left = deadline - monotonic()
            if left <= 0:
                raise Review("page_not_settled")
            sleep(min(0.18, left))

    def target(
        self,
        hwnd,
        page_id,
        selector,
        timeout,
        *,
        action=None,
        expected_value=None,
        wait_page=False,
        provider="uia",
        row_lookup=None,
    ):
        deadline = monotonic() + timeout
        while True:
            try:
                window, observation, current_page = self.snapshot(
                    hwnd, provider, deadline - monotonic()
                )
            except Review as exc:
                left = deadline - monotonic()
                if exc.reason != "provider_not_ready" or left <= 0:
                    raise
                sleep(min(0.12, left))
                continue
            if current_page != page_id:
                if not wait_page or monotonic() >= deadline:
                    raise page_changed(
                        observation, selector, provider, page_id, current_page
                    )
                sleep(min(0.12, max(0, deadline - monotonic())))
                continue
            nodes = observation.elements
            if row_lookup:
                from .structured import match_row

                nodes = match_row(nodes, *row_lookup)
            node = resolve(
                nodes,
                selector,
                provider=provider,
                expected_page_id=page_id,
                current_page_id=current_page,
            )
            if node and (not action or (node.enabled and action in node.actions)):
                if expected_value is None or confirmed_value(node) == expected_value:
                    return window, observation, node
            left = deadline - monotonic()
            if left <= 0:
                reason = (
                    "target_missing"
                    if node is None
                    else "control_not_actionable"
                    if action
                    else "value_unconfirmed"
                )
                raise selector_review(reason, nodes, selector, provider, page_id, current_page)
            sleep(min(0.12, left))

    def dispatch(
        self,
        hwnd,
        observation,
        node,
        op,
        value,
        timeout,
        provider,
        method=None,
        *,
        before_send=None,
    ):
        import win32gui

        foreground = win32gui.GetForegroundWindow()
        ticket = Dispatch()

        def recheck(local):
            try:
                fresh = local.revalidate(observation, node.id, op)
            except Exception:
                raise Review("target_changed_before_action") from None
            if win32gui.GetForegroundWindow() != foreground:
                raise Review("foreground_changed_before_action")
            return fresh

        # Some UIA providers keep Invoke() on the stack until the newly opened modal closes.
        # Keep each COM wrapper in its own apartment; hand off only immutable observation data.
        if not _action_slots.acquire(blocking=False):
            raise Review("provider_busy")
        ready, guard = Event(), Lock()
        started = cancelled = False

        def invoke():
            nonlocal started
            try:
                with native_session(self.pid) as local:
                    if local.app_id != self.app_id:
                        raise Review("application_mismatch")
                    separate = WindowsBackend(
                        hwnd, self.pid, Path("."), backend=provider, screenshots=False
                    )
                    fresh = recheck(separate)
                    try:
                        if method == "foreground_click":
                            perform = separate.prepare_foreground_click(
                                fresh.element(node.id)
                            )
                        else:
                            perform = separate.prepare_action(
                                Action(fresh.id, node.id, op, value), fresh
                            )
                    except (ValueError, OSError):
                        raise Review("target_changed_before_action") from None
                    if before_send is not None:
                        before_send()
                    with guard:
                        if cancelled:
                            return
                        self.check_active()
                        if win32gui.GetForegroundWindow() != foreground:
                            raise Review("foreground_changed_before_action")
                        started = True
                        ready.set()
                    perform()
                    ticket.done.set()
            except Exception as exc:
                ticket.error = (
                    Review(exc.reason, exc.count, evidence=exc.evidence)
                    if isinstance(exc, Review)
                    else type(exc).__name__
                )
            finally:
                ticket.done.set()
                ready.set()
                _action_slots.release()

        try:
            Thread(target=invoke, name="Recipe control invocation", daemon=True).start()
        except RuntimeError:
            _action_slots.release()
            raise Review("provider_busy") from None
        ready.wait(max(timeout, 0.5))
        with guard:
            if not started:
                cancelled = True
                if isinstance(ticket.error, Review):
                    raise ticket.error
                if not ticket.done.is_set():
                    raise Review("provider_preparation_timeout")
                raise Review("provider_preparation_unavailable")
        return ticket

    def owned(self, hwnd):
        import win32gui
        import win32process
        import win32con

        windows = set()

        def visit(candidate, _):
            if (
                win32gui.IsWindowVisible(candidate)
                and win32gui.GetWindow(candidate, win32con.GW_OWNER) == hwnd
                and win32process.GetWindowThreadProcessId(candidate)[1] == self.pid
            ):
                windows.add(candidate)
            return True

        win32gui.EnumWindows(visit, None)
        return windows

    def wait_page_change(self, hwnd, expected_page, timeout, provider):
        deadline = monotonic() + timeout
        matched = False
        while True:
            if self.owned(hwnd):
                raise Review("unexpected_owned_window")
            try:
                observed = self.snapshot(hwnd, provider, deadline - monotonic())[2]
            except Review as exc:
                if exc.reason != "provider_not_ready":
                    raise
                observed = None
            if matched and observed == expected_page and not self.owned(hwnd):
                return
            matched = observed == expected_page
            left = deadline - monotonic()
            if left <= 0:
                raise Review("page_change_unconfirmed")
            sleep(min(0.1, left))

    def wait_owned(self, hwnd, previous, expected_page, timeout, provider):
        deadline = monotonic() + timeout
        while True:
            candidates = self.owned(hwnd) - previous
            matching = []
            for child in candidates:
                try:
                    if (
                        self.snapshot(child, provider, deadline - monotonic())[2]
                        == expected_page
                    ):
                        matching.append(child)
                except (OSError, RuntimeError, ValueError, Review):
                    continue
            if len(matching) > 1:
                raise Review("ambiguous_owned_window", len(matching))
            if matching and len(candidates) == 1:
                return matching[0]
            left = deadline - monotonic()
            if left <= 0:
                raise Review("owned_page_unconfirmed", len(candidates))
            sleep(min(0.1, left))


def recipe_context(
    hwnd: int,
    pid: int,
    provider: Provider = "uia",
    offset: int = 0,
    limit: int = 40,
    actionable_only: bool = True,
) -> dict[str, Any]:
    """Read a live page ID and selector fields. UIA shares IDs with the page map; Win32 exposes native dialog control IDs."""
    import pywintypes

    if offset < 0 or not 1 <= limit <= 200:
        raise ValueError("invalid_pagination")
    try:
        return _read_context(hwnd, pid, provider, offset, limit, actionable_only)
    except (OSError, OverflowError, pywintypes.error):
        return {"status": "unavailable", "reason": "target_window_unavailable", "provider": provider}


def _read_context(hwnd, pid, provider, offset, limit, actionable_only):
    with native_session(pid) as desktop:
        try:
            _, obs, page_id = desktop.stable_snapshot(hwnd, provider)
        except Review as exc:
            return {
                "status": "unavailable",
                "reason": exc.reason,
                "app_id": desktop.app_id,
                "provider": provider,
            }
        items = []
        by_id = {node.id: node for node in obs.elements}
        for node in obs.elements:
            if (actionable_only and not node.actions) or protected_ancestor(node, by_id):
                continue
            name, automation_id = (
                accessible_name(node),
                node.locator.get("automation_id"),
            )
            if not name and not automation_id:
                continue
            selector = {"role": node.role}
            if name and len(name) <= 160:
                selector["name"] = name
            if automation_id and len(automation_id) <= 160:
                selector["automation_id"] = automation_id
            if len(selector) > 1:
                items.append(
                    {
                        "target": selector,
                        "enabled": node.enabled,
                        "actions": node.actions,
                    }
                )
        return {
            "status": "ready",
            "app_id": desktop.app_id,
            "page_id": page_id,
            "provider": provider,
            "targets": items[offset : offset + limit],
            "next_offset": offset + limit if offset + limit < len(items) else None,
            "content_trust": "untrusted_observed_data",
        }
