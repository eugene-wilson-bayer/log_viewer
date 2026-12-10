"""Accept files dropped from Windows Explorer onto a Tk window, using only ctypes.

Tk has no built-in drag-and-drop. On Windows, a window marked with DragAcceptFiles is sent
WM_DROPFILES when files are dropped on it or on any of its child windows; this module hooks the
window procedure to catch that message.
"""

from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from collections.abc import Callable
from ctypes import wintypes

WM_DROPFILES = 0x0233
WM_COPYDATA = 0x004A
WM_COPYGLOBALDATA = 0x0049
MSGFLT_ALLOW = 1
GWLP_WNDPROC = -4
DROP_POLL_MS = 100

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

# Window procedures must stay alive for as long as their window exists.
_hooks: list[Callable[..., int]] = []


def enable_file_drop(window: tk.Tk | tk.Toplevel, on_drop: Callable[[list[str]], None]) -> bool:
    """Call on_drop(paths) from the Tk event loop when files are dropped on window.

    Returns False if file dropping isn't supported (i.e. not on Windows).
    """
    if sys.platform != "win32":
        return False

    # Private DLL instances so these argtypes don't clash with other code using ctypes.windll.
    user32 = ctypes.WinDLL("user32")
    shell32 = ctypes.WinDLL("shell32")
    user32.SetWindowLongPtrW.restype = ctypes.c_void_p
    user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p]
    user32.CallWindowProcW.restype = LRESULT
    user32.CallWindowProcW.argtypes = [ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
                                       wintypes.WPARAM, wintypes.LPARAM]
    user32.ChangeWindowMessageFilterEx.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.DWORD, ctypes.c_void_p]
    shell32.DragAcceptFiles.argtypes = [wintypes.HWND, wintypes.BOOL]
    shell32.DragQueryFileW.restype = wintypes.UINT
    shell32.DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.LPWSTR, wintypes.UINT]
    shell32.DragFinish.argtypes = [ctypes.c_void_p]

    window.update_idletasks()  # make sure the native window exists
    hwnd = int(window.wm_frame(), 16)  # the outer window, which contains all the widgets

    def dropped_paths(hdrop: int) -> list[str]:
        paths = []
        for i in range(shell32.DragQueryFileW(hdrop, 0xFFFFFFFF, None, 0)):
            length = shell32.DragQueryFileW(hdrop, i, None, 0)
            buffer = ctypes.create_unicode_buffer(length + 1)
            shell32.DragQueryFileW(hdrop, i, buffer, length + 1)
            paths.append(buffer.value)
        return paths

    # The window procedure runs inside Tcl's event loop without tkinter knowing; calling any Tk
    # method from it corrupts tkinter's thread state and crashes Python. So it only records the
    # drop, and a Tk timer hands it to on_drop.
    pending: list[list[str]] = []

    @WNDPROC
    def window_proc(hwnd_, msg, wparam, lparam):
        if msg == WM_DROPFILES:
            try:
                pending.append(dropped_paths(wparam))
            finally:
                shell32.DragFinish(wparam)
            return 0
        return user32.CallWindowProcW(old_proc, hwnd_, msg, wparam, lparam)

    def deliver_drops():
        try:
            while pending:
                on_drop(pending.pop(0))
        finally:  # keep polling even if on_drop raised
            window.after(DROP_POLL_MS, deliver_drops)

    old_proc = user32.SetWindowLongPtrW(hwnd, GWLP_WNDPROC, ctypes.cast(window_proc, ctypes.c_void_p))
    if not old_proc:
        return False
    _hooks.append(window_proc)

    # Allow drops from Explorer even when the viewer runs as administrator.
    for msg in (WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA):
        user32.ChangeWindowMessageFilterEx(hwnd, msg, MSGFLT_ALLOW, None)
    shell32.DragAcceptFiles(hwnd, True)
    deliver_drops()
    return True
