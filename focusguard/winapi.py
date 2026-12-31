# -*- coding: utf-8 -*-
"""Thin ctypes wrappers around the Win32 APIs used by FocusGuard.

Only read-only window inspection plus a targeted WM_CLOSE are used.  We never
terminate WeChat processes and never send input to the user's other apps.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Set, Tuple

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

EnumWindowsProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
WNDENUMPROC = EnumWindowsProc

# --- prototypes -------------------------------------------------------------
user32.EnumWindows.argtypes = [WNDENUMPROC, wt.LPARAM]
user32.EnumWindows.restype = wt.BOOL
user32.EnumChildWindows.argtypes = [wt.HWND, WNDENUMPROC, wt.LPARAM]
user32.EnumChildWindows.restype = wt.BOOL
user32.IsWindow.argtypes = [wt.HWND]
user32.IsWindow.restype = wt.BOOL
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.GetWindowRect.restype = wt.BOOL
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL
user32.GetForegroundWindow.restype = wt.HWND
user32.SetForegroundWindow.argtypes = [wt.HWND]
user32.SetForegroundWindow.restype = wt.BOOL
user32.AttachThreadInput.argtypes = [wt.DWORD, wt.DWORD, wt.BOOL]
user32.AttachThreadInput.restype = wt.BOOL
user32.BringWindowToTop.argtypes = [wt.HWND]
user32.BringWindowToTop.restype = wt.BOOL
user32.SetFocus.argtypes = [wt.HWND]
user32.SetFocus.restype = wt.HWND
user32.SetActiveWindow.argtypes = [wt.HWND]
user32.SetActiveWindow.restype = wt.HWND
user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
user32.GetAncestor.restype = wt.HWND
user32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
user32.ShowWindow.restype = wt.BOOL
user32.IsIconic.argtypes = [wt.HWND]
user32.IsIconic.restype = wt.BOOL
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.keybd_event.argtypes = [wt.BYTE, wt.BYTE, wt.DWORD, ctypes.c_size_t]
user32.keybd_event.restype = None

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL
kernel32.GetCurrentThreadId.restype = wt.DWORD

WM_CLOSE = 0x0010
WM_SYSCOMMAND = 0x0112
SC_CLOSE = 0xF060
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002
GA_ROOT = 2
GA_ROOTOWNER = 3
SW_SHOW = 5
SW_RESTORE = 9
SW_MINIMIZE = 6


def get_root_window(hwnd: int) -> int:
    try:
        return int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)
    except Exception:
        return hwnd


def get_root_owner(hwnd: int) -> int:
    """Return the top-level (owner-root) window; owned dialogs map to it."""
    try:
        return int(user32.GetAncestor(hwnd, GA_ROOTOWNER) or hwnd)
    except Exception:
        return hwnd


def minimize_window(hwnd: int) -> bool:
    try:
        return bool(user32.ShowWindow(hwnd, SW_MINIMIZE))
    except Exception:
        return False


def get_foreground_window() -> int:
    try:
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def force_foreground(hwnd: int) -> bool:
    """Reliably bring our own popup to the foreground from a background thread.

    Windows' foreground lock ignores a plain SetForegroundWindow from a process
    that did not receive the last input event.  Attaching to the current
    foreground input queue and tapping Alt transfers permission, so keystrokes
    land in the quiz entry instead of the app that happened to be focused.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if get_foreground_window() == hwnd:
        return True
    tid_me = kernel32.GetCurrentThreadId()
    fg = get_foreground_window()
    tid_fg = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    tid_target = user32.GetWindowThreadProcessId(hwnd, None)
    attached = []
    try:
        for tid in (tid_fg, tid_target):
            if tid and tid != tid_me and tid not in attached:
                if user32.AttachThreadInput(tid_me, tid, True):
                    attached.append(tid)
        try:
            user32.ShowWindow(hwnd, SW_RESTORE if user32.IsIconic(hwnd) else SW_SHOW)
        except Exception:
            pass
        user32.keybd_event(VK_MENU, 0, 0, 0)
        user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        user32.SetActiveWindow(hwnd)
        user32.SetFocus(hwnd)
    finally:
        for tid in attached:
            try:
                user32.AttachThreadInput(tid_me, tid, False)
            except Exception:
                pass
    return get_foreground_window() == hwnd


def enable_dpi_awareness() -> None:
    """Make window coordinates physical pixels on high-DPI displays."""
    try:
        # Windows 10 1703+: PER_MONITOR_AWARE_V2
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            user32.SetProcessDPIAware()
        except Exception:
            pass


def window_text(hwnd: int) -> str:
    try:
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 2)
        user32.GetWindowTextW(hwnd, buf, n + 2)
        return buf.value
    except Exception:
        return ""


def class_name(hwnd: int) -> str:
    try:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return buf.value
    except Exception:
        return ""


def is_window(hwnd: int) -> bool:
    try:
        return bool(hwnd) and bool(user32.IsWindow(hwnd))
    except Exception:
        return False


# The tray icon lives in the hidden-icons overflow flyout, so reaching FocusGuard
# means going through Explorer's shell chrome.  Those surfaces must never be
# mistaken for leaving the whitelist; actual File Explorer windows still count.
FILE_EXPLORER_CLASSES = frozenset({"CabinetWClass", "ExploreWClass"})


def is_shell_chrome_window(hwnd: int) -> bool:
    """True for Explorer's taskbar / tray overflow / Alt+Tab / desktop chrome."""
    if not hwnd:
        return False
    try:
        if process_name(window_pid(hwnd)) != "explorer.exe":
            return False
        cls = class_name(hwnd)
        if cls in FILE_EXPLORER_CLASSES:
            return False
        return True
    except Exception:
        return False


def window_pid(hwnd: int) -> int:
    try:
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except Exception:
        return 0


def process_name(pid: int) -> str:
    """Lower-case executable file name (e.g. ``msedge.exe``) for a PID."""
    path = process_path(pid)
    return os.path.basename(path) if path else ""


# Backwards-compatible private aliases used by the original detector code.
_window_text = window_text
_class_name = class_name


def send_unicode_text(text: str) -> None:
    """Type arbitrary text via SendInput with KEYEVENTF_UNICODE.

    This bypasses the active keyboard layout and IME, which makes it reliable
    for typing a whitelist URL into a browser omnibox.
    """

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wt.WORD),
            ("wScan", wt.WORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wt.LONG),
            ("dy", wt.LONG),
            ("mouseData", wt.DWORD),
            ("dwFlags", wt.DWORD),
            ("time", wt.DWORD),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    class _INPUTUNION(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]

    INPUT_KEYBOARD = 1
    KEYEVENTF_KEYUP = 0x0002
    KEYEVENTF_UNICODE = 0x0004

    data = (text or "").encode("utf-16-le")
    for i in range(0, len(data), 2):
        code = data[i] | (data[i + 1] << 8)
        for flags in (KEYEVENTF_UNICODE, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP):
            inp = INPUT()
            inp.type = INPUT_KEYBOARD
            inp.u.ki = KEYBDINPUT(0, code, flags, 0, 0)
            try:
                user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
            except Exception:
                pass
            time.sleep(0.004)


def send_key_combo(*vks: int, hold: float = 0.03) -> None:
    """Press a key combination such as Ctrl+L (0x11, 0x4C)."""
    for vk in vks:
        try:
            user32.keybd_event(vk, 0, 0, 0)
        except Exception:
            return
        time.sleep(hold)
    for vk in reversed(vks):
        try:
            user32.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
        except Exception:
            pass
        time.sleep(0.02)


def send_enter() -> None:
    try:
        user32.keybd_event(0x0D, 0, 0, 0)
        time.sleep(0.03)
        user32.keybd_event(0x0D, 0, KEYEVENTF_KEYUP, 0)
    except Exception:
        pass


def _rect(hwnd: int) -> tuple:
    r = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return (r.left, r.top, r.right, r.bottom)


_process_path_cache: Dict[int, str] = {}


def process_path(pid: int) -> str:
    """Return the lower-case full image path for a PID ('' if unavailable)."""
    cached = _process_path_cache.get(pid)
    if cached is not None:
        return cached
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        _process_path_cache[pid] = ""
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        size = wt.DWORD(520)
        ok = kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        path = buf.value.lower() if ok else ""
    finally:
        kernel32.CloseHandle(h)
    _process_path_cache[pid] = path
    return path


def _is_wechat_process(pid: int) -> tuple:
    """Return (is_wechat, process_name) for a PID."""
    path = process_path(pid)
    if not path:
        return False, ""
    base = os.path.basename(path)
    if base in ("weixin.exe", "wechat.exe"):
        return True, base
    if base == "wechatappex.exe":
        # WeCom also ships a process with this name; xwechat is WeChat's own.
        return ("\\tencent\\xwechat\\" in path or "\\tencent\\wechat\\" in path), base
    return False, base


@dataclass
class WindowCandidate:
    hwnd: int
    pid: int
    process: str
    cls: str
    title: str
    rect: tuple
    kind: str          # "chrome" or "title"
    top_level: bool = False

    @property
    def size(self) -> tuple:
        return (self.rect[2] - self.rect[0], self.rect[3] - self.rect[1])


def enum_visible_top_level() -> List[tuple]:
    """Return ``(hwnd, pid, title)`` for every visible top-level window."""
    rows: List[tuple] = []

    @EnumWindowsProc
    def cb(hwnd, _lparam):
        try:
            if user32.IsWindowVisible(hwnd):
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                rows.append((hwnd, int(pid.value), window_text(hwnd)))
        except Exception:
            pass
        return True

    user32.EnumWindows(cb, 0)
    return rows


def _top_level_wechat_windows() -> List[tuple]:
    roots = []

    @EnumWindowsProc
    def cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        ok, base = _is_wechat_process(pid.value)
        if ok:
            roots.append((hwnd, pid.value, base))
        return True

    user32.EnumWindows(cb, 0)
    return roots


def enum_wechat_candidates() -> List[WindowCandidate]:
    """Collect visible top-level and embedded windows owned by desktop WeChat.

    In Weixin 4.x, 视频号 opened from 发现 is *not* a separate top-level window:
    WeChat embeds a child ``WeChatAppEx.exe`` window with class
    ``Chrome_WidgetWin_0`` inside the main ``Weixin.exe`` window.  Therefore we
    walk all descendants of every visible top-level WeChat window.
    """
    found: Dict[int, WindowCandidate] = {}
    # Cache process paths only for the duration of one scan so a reused PID can
    # never inherit a stale "WeChat" classification from an earlier scan.
    _process_path_cache.clear()

    for root, pid, proc in _top_level_wechat_windows():
        handles = [root]

        @EnumWindowsProc
        def child_cb(hwnd, _lparam):
            handles.append(hwnd)
            return True

        try:
            user32.EnumChildWindows(root, child_cb, 0)
        except Exception:
            pass

        for hwnd in handles:
            if hwnd in found or not user32.IsWindowVisible(hwnd):
                continue
            cpid = wt.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(cpid))
            pid_val = cpid.value or pid
            ok, base = _is_wechat_process(pid_val)
            if not ok:
                continue
            cls = _class_name(hwnd)
            title = _window_text(hwnd)
            rect = _rect(hwnd)
            w = rect[2] - rect[0]
            h = rect[3] - rect[1]

            # Chromium-based WeChatAppEx web view: never trust a lone title,
            # callers classify the page content through UI Automation.
            if cls.startswith("Chrome_WidgetWin") and w >= 160 and h >= 120:
                found[hwnd] = WindowCandidate(
                    hwnd, pid_val, base, cls, title, rect, "chrome", hwnd == root
                )
                continue

            # Legacy / standalone Channels windows: only accept titles from
            # known webview-like classes, so a chat with a friend named
            # "视频号" (a Qt main window) can never trigger a false positive.
            low_title = title.strip().lower()
            web_like = (
                cls.startswith("Chrome_WidgetWin")
                or cls.startswith("MMUIRenderWindow")
                or "channel" in cls.lower()
            )
            if web_like and ("视频号" in title or low_title in ("channels", "wechat channels")):
                found[hwnd] = WindowCandidate(
                    hwnd, pid_val, base, cls, title, rect, "title", hwnd == root
                )
    return list(found.values())


def is_alive_visible(hwnd: int) -> bool:
    try:
        return bool(user32.IsWindow(hwnd)) and bool(user32.IsWindowVisible(hwnd))
    except Exception:
        return False


def request_close(hwnd: int) -> bool:
    """Ask a single WeChat webview window to close (never kills a process)."""
    try:
        return bool(user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))
    except Exception:
        return False


def wait_until_closed(hwnd: int, timeout: float = 0.9) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not is_alive_visible(hwnd):
            return True
        time.sleep(0.05)
    return not is_alive_visible(hwnd)


def close_channels_window(hwnd: int) -> bool:
    """Close one detected Channels view; retry with WM_CLOSE, then SC_CLOSE.

    The caller has already positively identified this exact HWND as Channels.
    """
    request_close(hwnd)
    if wait_until_closed(hwnd, 0.8):
        return True
    try:
        user32.PostMessageW(hwnd, WM_SYSCOMMAND, SC_CLOSE, 0)
    except Exception:
        pass
    if wait_until_closed(hwnd, 0.6):
        return True
    request_close(hwnd)
    return wait_until_closed(hwnd, 0.6)
