"""Synthetic Windows target for the target-wait, page-map and OCR benchmarks."""
import ctypes
import json
import os
from pathlib import Path
import sys

import win32api
import win32con as w
import win32gui as g
import win32ui

START_DELAY = w.WM_APP + 21
REMOVE_PANEL = w.WM_APP + 22
MENU_SAVE, TOOLBAR_SAVE = 4101, 4102
TITLE = "Desktop Delta reading benchmark"


def run(folder):
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    font = win32ui.CreateFont({"name": "Segoe UI", "height": -32, "weight": 600})
    area = (12, 215, 325, 277)
    handles = {}
    def proc(hwnd, msg, wp, lp):
        if msg == w.WM_PAINT:
            dc, paint = g.BeginPaint(hwnd)
            old = g.SelectObject(dc, font.GetSafeHandle())
            g.SetBkMode(dc, w.TRANSPARENT)
            g.DrawText(dc, "LOCAL OCR", -1, area, w.DT_SINGLELINE | w.DT_VCENTER | w.DT_CENTER)
            g.SelectObject(dc, old)
            g.EndPaint(hwnd, paint)
            return 0
        if msg == START_DELAY:
            g.SetWindowText(handles["status"], "Loading")
            ctypes.windll.user32.SetTimer(hwnd, 1, 550, None)
            return 0
        if msg == w.WM_TIMER and wp == 1:
            ctypes.windll.user32.KillTimer(hwnd, 1)
            g.SetWindowText(handles["status"], "Ready for review")
            return 0
        if msg == REMOVE_PANEL:
            g.DestroyWindow(handles["panel"])
            return 0
        if msg == w.WM_COMMAND and wp & 0xffff in (MENU_SAVE, TOOLBAR_SAVE):
            menu = wp & 0xffff == MENU_SAVE
            try:
                g.GetSaveFileNameW(hwndOwner=hwnd, InitialDir=str(folder), File="sample-A.txt" if menu else "sample-B.txt",
                    Title="Desktop Delta synthetic Save As", Filter="Text\x00*.txt\x00\x00",
                    Flags=w.OFN_EXPLORER | w.OFN_NOCHANGEDIR | w.OFN_DONTADDTORECENT)
            except g.error as exc:
                if exc.winerror:  # Cancel returns zero.
                    raise
            return 0
        if msg == w.WM_DESTROY:
            g.PostQuitMessage(0)
            return 0
        return g.DefWindowProc(hwnd, msg, wp, lp)

    wc = g.WNDCLASS()
    wc.lpszClassName = "DesktopDeltaFixture021"
    wc.hInstance = win32api.GetModuleHandle(None)
    wc.hbrBackground = g.GetSysColorBrush(w.COLOR_WINDOW)
    wc.lpfnWndProc = proc
    g.RegisterClass(wc)
    menu = g.CreateMenu()
    file_menu = g.CreatePopupMenu()
    g.AppendMenu(file_menu, w.MF_STRING, MENU_SAVE, "Save As")
    g.AppendMenu(menu, w.MF_POPUP, file_menu, "File")
    root = g.CreateWindowEx(0, wc.lpszClassName, TITLE, w.WS_OVERLAPPEDWINDOW, 120, 100, 580, 365,
                            0, menu, wc.hInstance, None)
    def child(cls, label, box, parent, control_id):
        return g.CreateWindowEx(0, cls, label, w.WS_VISIBLE | w.WS_CHILD, *box, parent, control_id, wc.hInstance, None)
    panel = child("Static", "Review panel", (10, 5, 240, 65), root, 201)
    handles.update(panel=panel, status=child("Static", "Loading", (2, 30, 185, 22), panel, 202))
    # A lookalike outside the panel must not satisfy a subtree wait.
    child("Static", "Ready for review", (260, 18, 180, 22), root, 203)
    handles["toolbar"] = child("Button", "Toolbar Save As", (8, 72, 150, 28), root, TOOLBAR_SAVE)
    for n in range(32):
        child("Static", f"Field {n+1:02d}", (8 + (n % 8)*69, 110 + (n//8)*23, 65, 21), root, 300+n)
    g.ShowWindow(root, w.SW_SHOWNORMAL)
    g.UpdateWindow(root)
    try:
        g.SetForegroundWindow(root)
    except g.error:
        pass
    x, y = g.ClientToScreen(root, (0, 0))
    left, top, _, _ = g.GetWindowRect(root)
    info = dict(hwnd=root, pid=os.getpid(), **handles,
                rect=[x-left+area[0], y-top+area[1], x-left+area[2], y-top+area[3]])
    marker = folder / "fixture.tmp"
    marker.write_text(json.dumps(info), encoding="ascii")
    marker.replace(folder / "fixture.json")
    g.PumpMessages()


if __name__ == "__main__":
    run(Path(sys.argv[1]))
