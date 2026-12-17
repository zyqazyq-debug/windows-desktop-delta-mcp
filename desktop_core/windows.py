"""Windows native observation/execution adapter. Requires explicit HWND and PID.

Screen capture is visible-screen only. No promise of occluded/minimized capture.
UIA pattern operations do not imply keyboard focus. No arbitrary key injection in v0.1.
"""
from pathlib import Path
from copy import copy
from functools import partial
import ctypes
import os
import re

from .models import Element, Observation, uid, digest


def _rich_edit_class(name):
    # Windows Forms appends an implementation suffix to its native RichEdit class.
    return bool(re.fullmatch(r"(?:windowsforms\d+\.)?richedit(?:\d+[aw]?|d2d(?:pt)?)?(?:\.app\..*)?",
                             name or "", re.IGNORECASE))


def _native_rich_text(hwnd, root_hwnd, process_id, max_chars):
    from ctypes import wintypes
    import win32con
    import win32gui
    import win32process

    if (not win32gui.IsWindow(hwnd) or win32gui.GetAncestor(hwnd, win32con.GA_ROOT) != root_hwnd
            or win32process.GetWindowThreadProcessId(hwnd)[1] != process_id
            or not _rich_edit_class(win32gui.GetClassName(hwnd))):
        raise ValueError("element_no_longer_in_window")
    if win32gui.GetWindowLong(hwnd, win32con.GWL_STYLE) & win32con.ES_PASSWORD:
        raise ValueError("protected_text")
    buffer = ctypes.create_unicode_buffer(max_chars + 2)
    length = ctypes.c_size_t()
    send = ctypes.windll.user32.SendMessageTimeoutW
    send.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                     wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    send.restype = wintypes.LPARAM
    ok = send(hwnd, win32con.WM_GETTEXT, len(buffer), ctypes.addressof(buffer),
              win32con.SMTO_ABORTIFHUNG | win32con.SMTO_BLOCK, 1200, ctypes.byref(length))
    if not ok:
        raise ValueError("native_text_unavailable")
    return _bounded_text(buffer.value, max_chars)


def _bounded_text(value, max_chars):
    # UI Automation counts UTF-16 units. Discard an incomplete pair at the boundary.
    encoded = value.encode("utf-16-le", errors="surrogatepass")
    boundary = 2 * max_chars
    return encoded[:boundary].decode("utf-16-le", errors="ignore"), len(encoded) > boundary


def _learning_control(control, role, protected):
    """Skip document text, window titles, static text and list values during passive sampling."""
    from .page_map import COMMAND_ROLES
    if protected:
        return "", "", "control_name", []
    if role in COMMAND_ROLES:
        label = control.element_info.name or ""
        return label, label, "control_name", []
    if role not in ("Edit", "ComboBox"):
        return "", "", "control_name", []
    # The regular UIA wrapper may call DocumentRange.GetText(-1) even for a window caption.
    # A text provider's document is never a label. Never use it to identify a mapped field.
    try:
        control.iface_text
        label = ""
    except Exception:
        label = control.element_info.name or ""
    try:
        value = control.iface_value
        editable = role == "Edit" and not value.CurrentIsReadOnly and control.element_info.automation_id
        # Only an editable text field with an identifier can contribute to a workflow parameter.
        # SequenceObserver keeps a short-lived keyed digest. Neither the value nor digest goes to SQLite.
        if editable:
            text = value.CurrentValue or ""
            return label if label != text else "", text, "uia_value", ["set_text"]
    except Exception:
        pass
    return "", "", "control_name", []


def _provider_identity(info):
    try:
        runtime_id = getattr(info, "runtime_id", None)
    except Exception:
        runtime_id = None
    if runtime_id:
        return ("uia", tuple(runtime_id))
    if info.handle:
        return ("hwnd", info.handle)
    return None


class WindowsBackend:
    def __init__(self, hwnd: int, pid: int, artifacts: Path, backend="uia", screenshots=True, capture_mode="screen"):
        if os.name != "nt":
            raise RuntimeError("Windows_required")
        from pywinauto import Desktop
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except AttributeError:
            ctypes.windll.user32.SetProcessDPIAware()
        self.desktop = Desktop(backend=backend)
        self.hwnd, self.pid = hwnd, pid
        self.artifacts = Path(artifacts).resolve()
        if screenshots:
            self.artifacts.mkdir(parents=True, exist_ok=True)
        self.screenshots, self.backend = screenshots, backend
        if capture_mode not in {"screen", "printwindow"}:
            raise ValueError("unsupported_capture_mode")
        self.capture_mode = capture_mode
        self._wrappers = {}
        self._anchor = None
        self.scope_key = None
        self.last_enumerated = 0

    def subtree(self, element_id, snapshot_id):
        """Bind a new sampler to the provider object captured in one window."""
        wrapper = self._wrappers.get(element_id)
        if wrapper is None:
            raise ValueError("subtree_root_missing")
        sampler = copy(self)
        sampler._wrappers = {}
        if self._anchor is None or self._anchor[0] != element_id:
            try:
                identity = _provider_identity(wrapper.element_info)
            except Exception as exc:
                raise ValueError("subtree_root_unavailable") from exc
            if identity is None:
                raise ValueError("subtree_identity_unavailable")
            sampler._anchor = (element_id, wrapper, identity)
            sampler.scope_key = (snapshot_id, element_id)
        return sampler

    def _subtree_root(self, window):
        key, wrapper, identity = self._anchor
        try:
            info = wrapper.element_info
            if _provider_identity(info) == identity and wrapper.is_visible():
                window_id = _provider_identity(window.element_info)
                for _ in range(128):
                    if info is None:
                        break
                    if window_id is not None and _provider_identity(info) == window_id:
                        return wrapper
                    info = info.parent
        except Exception:
            pass
        raise ValueError("subtree_root_unavailable")

    def root(self):
        window = self.desktop.window(handle=self.hwnd).wrapper_object()
        if window.process_id() != self.pid:
            raise ValueError("window_process_changed")
        if not window.is_visible() or not window.is_enabled() or window.is_minimized():
            raise ValueError("window_unavailable_or_modal")
        return window

    def observe(self, *, learning=False):
        if learning and (self.backend != "uia" or self.screenshots):
            raise ValueError("passive_observation_requires_uia_without_screenshots")
        root = self.root()
        rect = root.rectangle()
        width, height = rect.width(), rect.height()
        elements, wrappers = [], {}
        anchor = self._subtree_root(root) if self._anchor else root
        controls = [anchor, *anchor.descendants()]
        self.last_enumerated = len(controls)
        for index, control in enumerate(controls):
            if not control.is_visible():
                continue
            info = control.element_info
            # Some providers expose runtime_id only on a later query. Structural fallback
            # is snapshot-local, and the full scene is rechecked before every action.
            native = control.handle
            identity = str(native) if native else digest([index, getattr(info, "control_type", ""),
                                                         getattr(info, "automation_id", "")])[:20]
            key = self.backend + ":" + identity
            if self._anchor:
                # A local index is meaningful only inside this bound subtree.
                if not native:
                    key = self.backend + ":sub:" + digest([self.scope_key, identity])[:20]
                if index == 0:
                    key = self._anchor[0]
            if key in wrappers:
                continue
            r = control.rectangle()
            role = getattr(info, "control_type", None) or control.friendly_class_name()
            native_class = info.class_name if native else ""
            rich_edit = _rich_edit_class(native_class)
            actions = []
            protected = False
            if rich_edit:
                import win32con
                import win32gui
                protected = bool(win32gui.GetWindowLong(native, win32con.GWL_STYLE) & win32con.ES_PASSWORD)
            elif self.backend == "uia" and role in {"Edit", "Document", "ComboBox"}:
                try:
                    protected = bool(info.element.CurrentIsPassword)
                except Exception:
                    protected = learning
            elif self.backend == "win32" and role == "Edit":
                import win32con
                protected = bool(control.style() & win32con.ES_PASSWORD)
            if learning:
                name, text, text_source, actions = _learning_control(control, role, protected)
            else:
                name = "" if protected else (control.window_text() or "")
                text = name
                text_source = "control_name"
                try:
                    if self.backend == "uia":
                        value = control.iface_value
                        if not protected:
                            text = value.CurrentValue or ""
                            text_source = "uia_value"
                        if not value.CurrentIsReadOnly and role in {"Edit", "ComboBox"}:
                            actions.append("set_text")
                    elif self.backend == "win32" and role == "Edit":
                        actions.append("set_text")
                        text_source = "win32_text"
                except Exception:
                    pass
                try:
                    if self.backend == "uia":
                        control.iface_invoke
                        actions.append("invoke")
                    elif role == "Button":
                        actions.append("invoke")
                except Exception:
                    pass
            wrappers[key] = control
            locator = {"handle": native, "protected": protected, "automation_id": getattr(info, "automation_id", "")}
            if not protected and not learning:
                try:
                    if role in {"CheckBox", "ToggleButton"}:
                        state = (control.iface_toggle.CurrentToggleState if self.backend == "uia"
                                 else control.get_check_state())
                        if state in (0, 1):
                            locator["checked"] = bool(state)
                    elif role in {"RadioButton", "ListItem", "TabItem", "DataItem", "TreeItem"}:
                        if self.backend == "uia":
                            locator["selected"] = bool(control.iface_selection_item.CurrentIsSelected)
                        elif role == "RadioButton":
                            locator["selected"] = bool(control.get_check_state())
                    elif role == "ComboBox" and text_source == "control_name":
                        if self.backend == "uia":
                            selection = control.iface_selection.GetCurrentSelection()
                            if selection.Length == 1:
                                text = selection.GetElement(0).CurrentName or ""
                                text_source = "uia_selection"
                        else:
                            text = control.selected_text()
                            text_source = "win32_selection"
                except Exception:
                    # Unsupported or indeterminate states stay unknown, never false.
                    pass
            if self.backend == "win32" and native and native != self.hwnd and not locator["automation_id"]:
                control_id = control.control_id()
                if isinstance(control_id, int) and 0 < control_id <= 65535:
                    locator["automation_id"] = str(control_id)
            if name != text:
                locator["name"] = name
            if rich_edit:
                locator.update(rich_edit_class=native_class, process_id=control.process_id())
            elements.append(Element(key, role, text,
                (r.left-rect.left, r.top-rect.top, r.right-rect.left, r.bottom-rect.top),
                self.backend, actions, control.is_enabled(), text_source=text_source,
                locator=locator))
        provider_keys = {}
        for key, wrapper in wrappers.items():
            identity = _provider_identity(wrapper.element_info)
            if identity is not None:
                provider_keys[identity] = key if identity not in provider_keys else None
        for element in elements[1:]:
            try:
                parent = wrappers[element.id].element_info.parent
                if parent is not None:
                    element.parent_id = provider_keys.get(_provider_identity(parent))
            except Exception:
                # An unavailable provider parent leaves the element independently browsable.
                continue
        shot = None
        if self.screenshots and self.capture_mode == "printwindow":
            from PIL import Image
            import win32gui
            import win32ui
            dc = win32gui.GetWindowDC(self.hwnd)
            source_dc = win32ui.CreateDCFromHandle(dc)
            memory_dc = source_dc.CreateCompatibleDC()
            bitmap = win32ui.CreateBitmap()
            old_bitmap = None
            try:
                bitmap.CreateCompatibleBitmap(source_dc, width, height)
                old_bitmap = memory_dc.SelectObject(bitmap)
                print_window = ctypes.windll.user32.PrintWindow
                print_window.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
                if not print_window(self.hwnd, memory_dc.GetSafeHdc(), 2):
                    raise ValueError("printwindow_failed")
                frame = Image.frombuffer("RGB", (width,height), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
                lo,hi = frame.convert("L").getextrema()
                if hi-lo < 5:
                    raise ValueError("printwindow_blank_frame")
                if root.rectangle() != rect:
                    raise ValueError("capture_target_moved")
                shot = str(self.artifacts / f"{uid()}.png")
                frame.save(shot)
            finally:
                if old_bitmap is not None:
                    memory_dc.SelectObject(old_bitmap)
                win32gui.DeleteObject(bitmap.GetHandle())
                memory_dc.DeleteDC()
                source_dc.DeleteDC()
                win32gui.ReleaseDC(self.hwnd, dc)
        elif self.screenshots:
            from PIL import ImageGrab
            foreground = ctypes.windll.user32.GetForegroundWindow
            foreground.restype = ctypes.c_void_p
            if foreground() != self.hwnd:
                raise ValueError("visible_capture_target_not_foreground")
            shot = str(self.artifacts / f"{uid()}.png")
            frame = ImageGrab.grab(bbox=(rect.left, rect.top, rect.right, rect.bottom), all_screens=True)
            current = root.rectangle()
            if foreground() != self.hwnd or current != rect:
                raise ValueError("visible_capture_target_changed")
            frame.save(shot)
        self._wrappers = wrappers
        return Observation(f"windows:{self.pid}:{self.hwnd}", width, height, elements,
            {"origin_screen_pixels": [rect.left, rect.top], "backend": self.backend,
             "capture": self.capture_mode, "title": "" if learning else root.window_text(), "window_class": root.class_name(),
             **({"scope_root": self._anchor[0]} if self._anchor else {})}, shot)

    def element_text(self, element, max_chars):
        """Read text from this captured provider element without changing its selection or focus."""
        if element.locator.get("protected"):
            raise ValueError("protected_text")
        wrapper = self._wrappers[element.id]
        if self.backend == "uia":
            self.root()
            try:
                if wrapper.element_info.element.CurrentIsPassword:
                    raise ValueError("protected_text")
                pattern = wrapper.iface_text
            except ValueError:
                raise
            except Exception:
                pattern = None
            if pattern is not None:
                try:
                    raw = pattern.DocumentRange.GetText(max_chars + 1) or ""
                except Exception as exc:
                    raise ValueError("text_provider_unavailable") from exc
                value, truncated = _bounded_text(raw, max_chars)
                return value, "uia_text_pattern", truncated
        if element.locator.get("rich_edit_class"):
            value, truncated = _native_rich_text(element.locator["handle"], self.hwnd,
                                                 element.locator["process_id"], max_chars)
            return value, "native_rich_edit", truncated
        # The observation already captured this value. A label alone is not document text.
        if element.text_source in {"uia_value", "win32_text"} or element.role in {"Text", "Static"}:
            value, truncated = _bounded_text(element.text or "", max_chars)
            return value, element.text_source or "control_name", truncated
        raise ValueError("text_pattern_or_value_unavailable")

    def revalidate(self, before, element_id, kind):
        """Obtain the live wrapper again and verify the full scene before control dispatch."""
        fresh = self.observe()
        element = fresh.element(element_id)
        if fresh.fingerprint() != before.fingerprint() or not element.enabled or kind not in element.actions:
            raise ValueError("target_changed_or_unavailable")
        return fresh

    def prepare_action(self, action, before):
        self.root()
        e = before.element(action.element_id)
        control = self._wrappers[e.id]
        if not control.is_enabled() or not control.is_visible() or action.kind not in e.actions:
            raise ValueError("element_no_longer_actionable")
        if action.kind == "set_text":
            if self.backend == "uia":
                return partial(control.iface_value.SetValue, action.value)
            else:
                return partial(control.set_edit_text, action.value)
        elif action.kind == "invoke":
            if self.backend == "uia":
                return control.iface_invoke.Invoke
            elif control.class_name().lower() == "button":
                import win32con
                import win32gui
                return partial(win32gui.PostMessage, control.handle, win32con.BM_CLICK, 0, 0)
            else:
                return control.click
        else:
            raise ValueError("unsupported_action")

    def execute(self, action, before):
        self.prepare_action(action, before)()

    def prepare_foreground_click(self, element):
        """Bind a pointer click to the same live accessible control at its visible center."""
        import win32api
        import win32con
        import win32gui
        from .mcp_server import _geometry
        from .windows_input import send_left_click

        wrapper = self._wrappers[element.id]
        geometry = _geometry(self.hwnd, self.pid)
        left, top, right, bottom = geometry[0]
        x1, y1, x2, y2 = element.box
        if not (0 <= x1 < x2 <= right - left and 0 <= y1 < y2 <= bottom - top):
            raise ValueError("control_bounds_unavailable")
        point = left + (x1 + x2) // 2, top + (y1 + y2) // 2

        def check_point():
            if (_geometry(self.hwnd, self.pid) != geometry
                    or win32gui.GetAncestor(win32gui.WindowFromPoint(point), win32con.GA_ROOT) != self.hwnd
                    or not wrapper.is_enabled() or not wrapper.is_visible()
                    or self.desktop.from_point(*point).element_info != wrapper.element_info
                    or win32api.GetAsyncKeyState(win32con.VK_LBUTTON) & 0x8000):
                raise ValueError("control_point_unavailable")

        check_point()

        def click():
            check_point()
            win32api.SetCursorPos(point)
            check_point()
            if win32api.GetCursorPos() != point:
                raise ValueError("pointer_moved")
            send_left_click()

        return click
