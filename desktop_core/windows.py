"""Windows native observation/execution adapter. Requires explicit HWND and PID.

Screen capture is visible-screen only. No promise of occluded/minimized capture.
UIA pattern operations do not imply keyboard focus. No arbitrary key injection in v0.1.
"""
from pathlib import Path
import ctypes
import os

from .models import Element, Observation, uid, digest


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

    def root(self):
        window = self.desktop.window(handle=self.hwnd).wrapper_object()
        if window.process_id() != self.pid:
            raise ValueError("window_process_changed")
        if not window.is_visible() or not window.is_enabled() or window.is_minimized():
            raise ValueError("window_unavailable_or_modal")
        return window

    def observe(self):
        root = self.root()
        rect = root.rectangle()
        width, height = rect.width(), rect.height()
        elements, wrappers = [], {}
        for index, control in enumerate([root, *root.descendants()]):
            if not control.is_visible():
                continue
            info = control.element_info
            # Some providers expose runtime_id only on a later query. Structural fallback
            # is snapshot-local, and the full scene is rechecked before every action.
            native = control.handle
            identity = str(native) if native else digest([index, getattr(info, "control_type", ""),
                                                         getattr(info, "automation_id", "")])[:20]
            key = self.backend + ":" + identity
            if key in wrappers:
                continue
            r = control.rectangle()
            role = getattr(info, "control_type", None) or control.friendly_class_name()
            actions = []
            text = control.window_text()
            try:
                if self.backend == "uia":
                    value = control.iface_value
                    text = value.CurrentValue
                    if not value.CurrentIsReadOnly and role in {"Edit", "ComboBox"}:
                        actions.append("set_text")
                elif role == "Edit":
                    actions.append("set_text")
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
            elements.append(Element(key, role, text,
                (r.left-rect.left, r.top-rect.top, r.right-rect.left, r.bottom-rect.top),
                self.backend, actions, control.is_enabled(), locator={"handle": control.handle,
                "automation_id": getattr(info, "automation_id", "")}))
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
             "capture": self.capture_mode, "title": root.window_text()}, shot)

    def execute(self, action, before):
        self.root()
        e = before.element(action.element_id)
        control = self._wrappers[e.id]
        if not control.is_enabled() or not control.is_visible() or action.kind not in e.actions:
            raise ValueError("element_no_longer_actionable")
        if action.kind == "set_text":
            if self.backend == "uia":
                control.iface_value.SetValue(action.value)
            else:
                control.set_edit_text(action.value)
        elif action.kind == "invoke":
            if self.backend == "uia":
                control.iface_invoke.Invoke()
            elif control.class_name().lower() == "button":
                import win32con
                import win32gui
                win32gui.PostMessage(control.handle, win32con.BM_CLICK, 0, 0)
            else:
                control.click()
        else:
            raise ValueError("unsupported_action")
