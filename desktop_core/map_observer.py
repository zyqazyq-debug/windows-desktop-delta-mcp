"""Process-filtered accessibility events and foreground sampling for passive page maps."""
from collections import deque
from contextlib import contextmanager
import ctypes
from ctypes import wintypes
import ntpath
from pathlib import Path
from time import monotonic
import sqlite3

from .entry_context import entry_label, matches_heading
from .models import digest
from .passive_cache import cached_view
from .page_map import COMMAND_ROLES, structure
from .recipe_activity import RecordingBoundary
from .windows import WindowsBackend


def open_process(pid):
    import win32api
    import win32con
    return win32api.OpenProcess(win32con.SYNCHRONIZE | 0x1000, False, pid)


def application_key(handle):
    import win32process
    # Packaged apps can move into another versioned directory on update.
    get_id = getattr(ctypes.windll.kernel32, "GetApplicationUserModelId", None)
    if get_id is not None:
        size = wintypes.UINT(256)
        buf = ctypes.create_unicode_buffer(size.value)
        if get_id(wintypes.HANDLE(int(handle)), ctypes.byref(size), buf) == 0 and buf.value:
            return digest(["aumid", buf.value.casefold()])
    path = win32process.GetModuleFileNameEx(handle, 0)
    return digest(["exe", ntpath.normcase(ntpath.normpath(path))])


def application_info(pid):
    """Bind a local PID choice to its durable identity while the process handle is live."""
    import pywintypes
    import win32con
    import win32event
    import win32process
    if type(pid) is not int or not 0 < pid <= 0xffffffff:
        raise ValueError("positive_process_id_required")
    try:
        handle = open_process(pid)
        try:
            key = application_key(handle)
            name = ntpath.basename(win32process.GetModuleFileNameEx(handle, 0))
            if win32event.WaitForSingleObject(handle, 0) != win32con.WAIT_TIMEOUT:
                raise ValueError("process_exited")
            return key, name
        finally:
            handle.Close()
    except (OSError, pywintypes.error, OverflowError) as exc:
        raise ValueError("process_unavailable") from exc


class ForegroundVisit:
    """Reject a late UIA result after pause, permission changes, an app switch or shutdown."""

    def __init__(self, library, key, stop):
        self.library = library
        self.app_id = key
        self.stop = stop

    def _apply(self, method, *args, **kwargs):
        with self.library.lock:
            if self.stop.is_set() or not self.library.eligible(self.app_id):
                return False
            return getattr(self.library.maps[self.app_id], method)(*args, **kwargs)

    def update(self, *args, **kwargs):
        self.library.synchronize()
        if hwnd := kwargs.get("hwnd"):
            import win32gui
            if win32gui.GetForegroundWindow() != hwnd:
                self.break_route()
                return False
        return self._apply("update", *args, **kwargs)

    def checks_headings(self):
        if not self.library.checks_headings(self.app_id):
            return False
        self.library.synchronize(force=True)
        return not self.stop.is_set() and self.library.checks_headings(self.app_id)

    def state(self, *args):
        self._apply("state", *args)

    def break_route(self):
        self._apply("break_route")


def follow_foreground(library):
    """One worker follows the user. Off-list processes never get hooks, trees or pixels."""
    import pythoncom
    import pywintypes
    import win32event
    import win32gui as g
    import win32process
    import win32con as w

    handle = pid = key = None
    pythoncom.CoInitialize()
    try:
        while True:
            library.synchronize()
            with library.lock:
                if library.closed:
                    return
                stop = library.changed
                enabled = not library.error and not library.config.paused and any(
                    p.enabled for p in library.config.entries)
            hwnd = g.GetForegroundWindow() if enabled else None
            try:
                current = win32process.GetWindowThreadProcessId(hwnd)[1] if hwnd else None
                if handle is not None and (current != pid or win32event.WaitForSingleObject(handle, 0) != w.WAIT_TIMEOUT):
                    handle.Close()
                    handle = pid = key = None
                if current and handle is None:
                    candidate = open_process(current)
                    try:
                        key = application_key(candidate)
                    except Exception:
                        candidate.Close()
                        raise
                    pid, handle = current, candidate
                with library.lock:
                    admitted = handle is not None and library.eligible(key) and not stop.is_set()
            except (OSError, pywintypes.error, ValueError):
                stop.wait(.25)
                continue
            if not admitted:
                stop.wait(.08 if enabled else .5)
                continue
            # Multiple launchers with the same map directory cannot double-count the same visit.
            lock_key = digest([str(library.directory.resolve()).casefold(), key])
            mutex = win32event.CreateMutex(None, False, "Local\\WindowsDesktopDelta.Map." + lock_key)
            acquired = False
            visit = ForegroundVisit(library, key, stop)
            try:
                acquired = win32event.WaitForSingleObject(mutex, 0) in (0, 0x80)
                if not acquired:
                    visit.state("waiting", None, "recording_elsewhere")
                    stop.wait(.35)
                    continue
                if g.GetForegroundWindow() != hwnd:
                    continue
                visit.break_route()
                try:
                    record_process(visit, handle, pid, stop, release_on_blur=True)
                    visit.state("waiting", None)
                except Exception as exc:
                    visit.state("error", None, type(exc).__name__)
                    stop.wait(1.)
                finally:
                    visit.break_route()
            finally:
                if acquired:
                    win32event.ReleaseMutex(mutex)
                mutex.Close()
    finally:
        if handle is not None:
            handle.Close()
        pythoncom.CoUninitialize()


def command_regions(observation, fields):
    nodes = {n.id: n for n in observation.elements}
    admitted = {key for key, _ in fields}
    regions = []
    for node in nodes.values():
        if node.role not in COMMAND_ROLES or not node.enabled or node.locator.get("protected"):
            continue
        key = (node.role, str(node.locator.get("automation_id") or "")[:100],
               node.text[:100] if node.text_source == "control_name" else "")
        if key not in admitted:
            continue
        visited = {node.id}
        parent = nodes.get(node.parent_id)
        while parent and parent.id not in visited:
            if parent.locator.get("protected"):
                key = None
                break
            if parent.role in {"ToolBar", "MenuBar", "Menu"}:
                key += ("MenuBar" if parent.role == "Menu" else parent.role,)
            visited.add(parent.id)
            parent = nodes.get(parent.parent_id)
        if key and parent is None:
            regions.append((node.box, key[:4], node.locator.get("handle")))
    return regions


@contextmanager
def physical_coordinates():
    """Use the same DPI context for UIA bounds, window bounds and pointer positions.

    A GUI host can already have fixed the process DPI mode. Change the observer thread
    only, and restore it even if a window disappears or enumeration raises.
    """
    set_dpi = getattr(ctypes.windll.user32, "SetThreadDpiAwarenessContext", None)
    previous = None
    if set_dpi:
        set_dpi.argtypes = [ctypes.c_void_p]
        set_dpi.restype = ctypes.c_void_p
        previous = set_dpi(ctypes.c_void_p(-4)) or set_dpi(ctypes.c_void_p(-3))
    try:
        yield
    finally:
        if previous:
            set_dpi(previous)


def pointer_command(regions, point, source, target, is_child):
    """Do not attach a command when its native window disagrees with its hit box."""
    x, y = point
    native_hit = target != source and any(native == target for _, _, native in regions)
    matches = []
    for (left, top, right, bottom), key, native in regions:
        if not (left <= x < right and top <= y < bottom):
            continue
        if native_hit and native != target:
            continue
        if (native and source != target and native not in (source, target)
                and not is_child(native, target)):
            continue
        matches.append(((right - left) * (bottom - top), key))
    if matches:
        smallest = min(size for size, _ in matches)
        keys = {key for size, key in matches if size == smallest}
        if len(keys) == 1:
            return keys.pop()
    return None


def selected_menu_item(hwnd):
    import win32con as w
    import win32gui as g
    menu = g.GetMenu(hwnd)
    for _ in range(8):
        if not menu:
            break
        pos = next((i for i in range(g.GetMenuItemCount(menu))
                    if g.GetMenuState(menu, i, w.MF_BYPOSITION) & w.MF_HILITE), None)
        if pos is None:
            break
        submenu = g.GetSubMenu(menu, pos)
        if not submenu:
            label = ctypes.create_unicode_buffer(101)
            ctypes.windll.user32.GetMenuStringW(wintypes.HMENU(menu), pos, label, len(label), w.MF_BYPOSITION)
            return ("MenuItem", str(g.GetMenuItemID(menu, pos)), label.value.replace("&", "").split("\t")[0], "MenuBar")
        menu = submenu
    return None


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                *((name, wintypes.HWND) for name in ("active", "focus", "capture", "menu", "move", "caret")),
                ("caret_rect", wintypes.RECT)]


def in_native_menu(hwnd):
    import win32process
    info = GuiThreadInfo()
    info.size = ctypes.sizeof(info)
    tid, _ = win32process.GetWindowThreadProcessId(hwnd)
    return (ctypes.windll.user32.GetGUIThreadInfo(tid, ctypes.byref(info)) and
            info.flags & (0x4 | 0x10) and (info.menu == hwnd or info.active == hwnd))


def sample_delay(stable, elapsed):
    """Recheck a new view for delayed controls. Slow providers get time to recover."""
    delay = (.20, .32, .46)[stable] if stable < 3 else 1.25
    return max(delay, min(2.5, 2 * elapsed))


def short_click(released, hint, pressed_at, now):
    """Only accelerate a fresh gesture made over a known command in this view."""
    return bool(released and hint and hint[1] == "pointer_observed"
                and pressed_at <= hint[0] <= now and 0 <= now - pressed_at < .7)


def holding_click(held, pressed_at, now):
    """Don't let a periodic UIA read cover the release. A long press still gets normal sampling."""
    return held and 0 <= now - pressed_at < .35


def window_transition(source, source_owner, foreground, owner, entry):
    """Keep commands on an owned dialog and its return, even when the main window has a hidden owner."""
    if not source or source == foreground or owner == source or source_owner == foreground:
        return False, entry
    if owner:
        # An intermediate dialog may have vanished. An earlier command cannot explain this one.
        return not entry, None
    return not entry, entry


def related_handoff(source, source_owner, reading, pid, stop):
    """UIA can lose the old HWND just before a modal gains focus or returns to its owner."""
    import pywintypes
    import win32con as w
    import win32gui as g
    import win32process
    if not source or reading != source:
        return False
    # Preserve only a proven parent/child transition. Do not retry a read against a dead window.
    for _ in range(8):
        if stop.is_set():
            return False
        current = g.GetForegroundWindow()
        if current and current != source:
            try:
                return (win32process.GetWindowThreadProcessId(current)[1] == pid and
                        (current == source_owner or g.GetWindow(current, w.GW_OWNER) == source))
            except (OSError, pywintypes.error):
                return False
        if stop.wait(.025):
            return False
    return False


def confirmed_view(backend, last_view, wait_next, *, batch=None, still_current=None, heading=""):
    """Require two matching structural reads for a new page. Never store a half-built tree."""
    previous = first = None
    previous_match = False
    for attempt in range(3):
        obs = None
        if batch is not None:
            # Issue independent COM requests. No shared snapshot is used for confirmation.
            if not still_current():
                return None
            try:
                obs = batch()
            except Exception:
                obs = None
            if not still_current():
                return None
            if obs is None:
                batch = None
        if obs is None:
            obs = backend.observe(learning=True)
        matching = False
        if heading:
            if not still_current():
                return None
            if obs.metadata.get("learning_batch"):
                matching = obs.metadata.pop("batch_match", False)
            else:
                matching = matches_heading(obs, backend.pid, heading,
                                           lambda key: backend._wrappers[key].element_info.element)
            if not still_current():
                return None
        fields, handles = structure(obs)
        identity = (backend.hwnd, obs.metadata["window_class"], tuple(fields))
        if (attempt == 0 and batch is None and identity == last_view) or identity == previous:
            # A blank or partially repainted tree has no control distinct from both endpoints.
            # Only break the route if there was evidence of a third view.
            interrupted = False
            if attempt > 1 and last_view:
                known = {key for view in (last_view, identity) for key, _ in view[2]}
                interrupted = any((key[1] or key[2]) and key not in known for key, _ in first[2])
            if previous_match and matching and not interrupted:
                obs.metadata["entry_match"] = digest(heading)
            return obs, fields, handles, identity, interrupted
        if not attempt:
            first = identity
        previous, previous_match = identity, matching
        if attempt < 2 and batch is None and not wait_next():
            break
    return None


@physical_coordinates()
def record_process(atlas, process, pid, stop, *, release_on_blur=False):
    import win32api
    import win32con as w
    import win32event
    import win32gui as g
    import win32process

    user32 = ctypes.windll.user32
    callback_type = ctypes.WINFUNCTYPE(None, wintypes.HANDLE, wintypes.DWORD, wintypes.HWND,
                                       wintypes.LONG, wintypes.LONG, wintypes.DWORD, wintypes.DWORD)
    hook = user32.SetWinEventHook
    hook.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.HMODULE, callback_type,
                     wintypes.DWORD, wintypes.DWORD, wintypes.DWORD)
    hook.restype = wintypes.HANDLE
    unhook = user32.UnhookWinEvent
    unhook.argtypes = (wintypes.HANDLE,)
    queue = deque(maxlen=128)
    handles, regions = {}, []
    sampled_bounds = None
    origin = (0, 0)
    source = pending = source_owner = 0
    last_view = None
    hint = None
    pressed_at = 0.
    menu_active = held = False
    next_sample = outside_since = pending_since = stable = 0
    dirty_since = last_change = 0

    @callback_type
    def receive(_hook, event, hwnd, obj, child, tid, timestamp):
        queue.append((event, hwnd, obj, child, timestamp))

    def note(when, kind, key):
        nonlocal hint
        # Do not replace a named command with a later container-only or focus-only signal.
        if hint and when - hint[0] < 1.2:
            if kind == "focus_observed" and hint[1] != kind:
                return
            if kind == hint[1] and len(hint[2]) == 4 and hint[2][2] and not key[2]:
                return
            if kind == "invoke_observed" and key[0] == "ToolBar" and hint[2][-1] == "ToolBar":
                return
        hint = (when, kind, key)

    def consume(now):
        nonlocal menu_active, dirty_since, last_change
        tick = ctypes.windll.kernel32.GetTickCount() & 0xffffffff
        while queue:
            event, hwnd, obj, child, stamp = queue.popleft()
            age = ((tick - stamp) & 0xffffffff) / 1000
            if not source or not hwnd or age > 3:
                continue
            when = now - age
            if event in (0x8002, 0x8003, 0x8004, 0x800A, 0x800C, 0x800E):
                dirty_since = dirty_since or when
                last_change = when
            elif event in (4, 6) and (hwnd == source or g.IsWindow(hwnd) and g.GetClassName(hwnd) == "#32768"):
                menu_active = True
                note(when, "menu_observed", ("MenuBar", "", "", "MenuBar"))
            elif event in (5, 7):
                menu_active = False
            elif event in (0x8005, 0x8013) and obj in (0, -4) and hwnd in handles:
                key = handles[hwnd]
                if child == 0 or key[0] == "ToolBar":
                    if key[0] == "ToolBar":
                        key = (*key[:3], "ToolBar")
                    note(when, "invoke_observed" if event == 0x8013 else "focus_observed", key)

    hooks = []
    boundary = RecordingBoundary(atlas.app_id)
    suppressed = False
    try:
        for first, last in ((4, 7), (0x8002, 0x8005), (0x800A, 0x800A), (0x800C, 0x800C),
                            (0x800E, 0x800E), (0x8013, 0x8013)):
            handle = hook(first, last, None, receive, pid, 0, 0)
            if handle:
                hooks.append(handle)
        while not stop.is_set() and win32event.WaitForSingleObject(process, 0) == w.WAIT_TIMEOUT:
            if release_on_blur:
                atlas.library.synchronize()
                if stop.is_set():
                    break
            g.PumpWaitingMessages()
            now = monotonic()
            foreground = g.GetForegroundWindow()
            try:
                selected = foreground and win32process.GetWindowThreadProcessId(foreground)[1] == pid
                if selected and (suppressed or boundary.skip_sample()):
                    queue.clear()
                    atlas.break_route()
                    source, pending, hint, handles, regions = 0, 0, None, {}, []
                    last_view = None
                    menu_active = held = suppressed = False
                    dirty_since = last_change = 0
                    stop.wait(.05)
                    continue
                consume(now)
                if not selected:
                    if not outside_since:
                        outside_since = now
                    if release_on_blur and (foreground or now-outside_since > .3):
                        return
                    # Windows can briefly have no foreground HWND as it opens a native modal.
                    if source and (foreground or now-outside_since > .3):
                        atlas.break_route()
                        source, pending, hint, handles, regions = 0, 0, None, {}, []
                        last_view = None
                        menu_active = held = False
                    stop.wait(.035)
                    continue
                outside_since = 0
                cls = g.GetClassName(foreground)
                if source and g.IsWindow(source) and (menu_active or in_native_menu(source)):
                    item = selected_menu_item(source)
                    note(now, "menu_observed", item or ("MenuBar", "", "", "MenuBar"))
                    if foreground == source or cls == "#32768":
                        stop.wait(.025)
                        continue
                if cls == "#32768":
                    stop.wait(.025)
                    continue
                released = False
                if foreground == source:
                    down = bool(win32api.GetAsyncKeyState(w.VK_LBUTTON) & 0x8000)
                    if down and not held:
                        pressed_at = now
                        hint = None
                        point = g.GetCursorPos()
                        target = g.WindowFromPoint(point)
                        if (target and g.GetAncestor(target, w.GA_ROOT) == source and sampled_bounds
                                and g.GetWindowRect(source) == sampled_bounds):
                            relative = (point[0] - origin[0], point[1] - origin[1])
                            key = pointer_command(regions, relative, source, target, g.IsChild)
                            if key:
                                note(now, "pointer_observed", key)
                    if held and not down:
                        released = True
                        dirty_since = dirty_since or now
                        last_change = now
                    held = down
                if pending != foreground:
                    pending, pending_since = foreground, now
                changed = dirty_since and (now - last_change >= .11 or now - dirty_since >= .45)
                due = released or changed or (not dirty_since and now >= next_sample)
                if holding_click(held, pressed_at, now) and foreground == source:
                    due = False
                if (foreground != source and now-pending_since >= .11) or (foreground == source and due):
                    dirty_since = last_change = 0
                    reading_bounds = g.GetWindowRect(foreground)
                    backend = WindowsBackend(foreground, pid, Path("."), screenshots=False)
                    burst = short_click(released, hint, pressed_at, now)
                    heading = entry_label(hint, last_view, foreground, now)
                    if heading and (not release_on_blur or not atlas.checks_headings()):
                        heading = ""

                    def still_current():
                        return (not stop.is_set() and g.GetForegroundWindow() == foreground
                                and not boundary.skip_sample())

                    batch = None
                    if (burst and last_view and foreground == source and len(last_view[2]) <= 48
                            and cls.startswith(("HwndWrapper[", "WindowsForms"))):
                        def batch():
                            return cached_view(foreground, pid, heading=heading)

                    view = confirmed_view(backend, last_view, lambda: (
                        not stop.wait(.021 if burst else .062) and still_current()),
                        batch=batch, still_current=still_current, heading=heading)
                    if boundary.skip_sample():
                        # A recipe started while UI Automation was enumerating the window.
                        suppressed = True
                        continue
                    if view and g.GetForegroundWindow() == foreground and not stop.is_set():
                        obs, fields, targets, last_view, interrupted = view
                        g.PumpWaitingMessages()
                        consume(monotonic())
                        if interrupted:
                            # A distinct intermediate structure was observed but not confirmed.
                            # It cannot justify teaching a direct shortcut to the settled page.
                            atlas.break_route()
                            hint = None
                        at_transition = pending_since if foreground != source else now
                        entry = hint[1:] if hint and -.6 <= at_transition-hint[0] <= 3 else None
                        owner = g.GetWindow(foreground, w.GW_OWNER)
                        cut, entry = window_transition(source, source_owner, foreground, owner, entry)
                        if cut:
                            # Switching independent windows of one program is not a navigation edge.
                            atlas.break_route()
                        recorded = atlas.update(obs.metadata["window_class"], owner, fields, entry,
                                                hwnd=foreground, observation=obs)
                        if recorded:
                            hint, menu_active = None, False
                        stable = 0 if released or recorded or foreground != source else min(3, stable + 1)
                        finished = monotonic()
                        next_sample = finished + sample_delay(stable, finished - now)
                        if burst and not recorded and foreground == source and finished - now < .12:
                            # A provider can still show the original page just after button-up.
                            # Recheck once on the next poll. Keep slow trees on the normal backoff.
                            dirty_since = last_change = 0
                            next_sample = finished
                        if source != foreground:
                            held = False
                        source, source_owner = foreground, owner
                        handles, regions = targets, command_regions(obs, fields)
                        origin = obs.metadata["origin_screen_pixels"]
                        sampled_bounds = reading_bounds if reading_bounds == g.GetWindowRect(source) else None
                        for _, key, native in regions:
                            if native:
                                handles[native] = key
                        atlas.state("recording", pid)
                    elif related_handoff(source, source_owner, foreground, pid, stop):
                        held = menu_active = False
                        pending = dirty_since = last_change = 0
                    else:
                        # Focus changed or the view never stabilized.
                        atlas.break_route()
                        last_view = None
                        source, pending, hint, handles, regions = 0, 0, None, {}, []
                        dirty_since = last_change = 0
                        held = menu_active = False
            except sqlite3.Error:
                raise
            except Exception as exc:
                if related_handoff(source, source_owner, foreground, pid, stop):
                    held = menu_active = False
                    pending = dirty_since = last_change = 0
                    continue
                atlas.break_route()
                last_view = None
                source, pending, hint, handles, regions = 0, 0, None, {}, []
                held = menu_active = False
                dirty_since = last_change = 0
                atlas.state("recording", pid, str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
            finally:
                # Keep only structural descriptors and short-lived edit digests between samples.
                backend = view = obs = None
            stop.wait(.012 if holding_click(held, pressed_at, monotonic()) else .035)
    finally:
        boundary.close()
        for handle in hooks:
            unhook(handle)
