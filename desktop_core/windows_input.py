"""Checked Win32 input primitives for the interactive desktop."""
import ctypes
from ctypes import wintypes


class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG),
                ("mouse_data", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra_info", ctypes.c_size_t)]


class KeyInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra_info", ctypes.c_size_t)]


class InputData(ctypes.Union):
    _fields_ = [("mouse", MouseInput), ("key", KeyInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("data", InputData)]


class GuiThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD),
                *[(name, wintypes.HWND) for name in (
                    "active", "focus", "capture", "menu_owner", "move_size", "caret")],
                ("caret_rect", wintypes.RECT)]


def keyboard_focus():
    info = GuiThreadInfo(size=ctypes.sizeof(GuiThreadInfo))
    query = ctypes.windll.user32.GetGUIThreadInfo
    query.argtypes = [wintypes.DWORD, ctypes.POINTER(GuiThreadInfo)]
    query.restype = wintypes.BOOL
    if not query(0, ctypes.byref(info)) or info.flags & 0x001E:
        return None
    return info.focus


def _send_pairs(events):
    batch = (Input * len(events))(*events)
    send = ctypes.windll.user32.SendInput
    send.argtypes = [wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int]
    send.restype = wintypes.UINT
    count = send(len(batch), batch, ctypes.sizeof(Input))
    if count % 2:
        send(1, ctypes.byref(batch[count]), ctypes.sizeof(Input))
    if count != len(batch):
        raise RuntimeError(f"send_input_inserted_{count}_of_{len(batch)}_events")


def send_left_click():
    _send_pairs([Input(0, InputData(mouse=MouseInput(flags=flags))) for flags in (0x0002, 0x0004)])


def send_unicode(text):
    encoded = text.encode("utf-16-le")
    units = [int.from_bytes(encoded[i:i+2], "little") for i in range(0, len(encoded), 2)]
    _send_pairs([Input(1, InputData(key=KeyInput(scan=unit, flags=flags)))
                 for unit in units for flags in (0x0004, 0x0006)])
