# -*- coding: utf-8 -*-
"""Read the active browser address bar via UI Automation and navigate back.

Tested on Microsoft Edge (Chromium) on Windows 11: the address bar exposes an
``EditControl`` with class ``OmniboxViewViews`` whose ValuePattern contains the
full URL.  Chrome and other Chromium browsers share this implementation; other
browsers are supported on a best-effort basis through a name lookup.

Only the address bar value is read.  Page content is never inspected, stored or
transmitted.
"""
from __future__ import annotations

import ctypes
import logging
import time
from collections import deque
from typing import Dict, Optional, Tuple

from . import uia_bus, winapi

from .focus import display_url, urls_match

# Upper bound for one address-bar read.  First (uncached) reads can take a few
# hundred milliseconds; a read that never returns must not freeze the caller.
READ_TIMEOUT_S = 2.0
# After a failed/timed-out read on one window, wait this long before trying
# that window again.  A busy or hung browser UIA provider must not make every
# monitor tick consume the shared UIA bus (and burn its rebuild budget).
FAIL_BACKOFF_S = 8.0

BROWSER_PROCESSES = {
    "msedge.exe",
    "chrome.exe",
    "chromium.exe",
    "brave.exe",
    "opera.exe",
    "vivaldi.exe",
    "firefox.exe",
    "360se.exe",
    "360chrome.exe",
    "360chromex.exe",
    "qqbrowser.exe",
    "sogouexplorer.exe",
    "2345explorer.exe",
}

_ADDRESS_NAME_HINTS = (
    "address and search bar",
    "地址和搜索栏",
    "enter address",
    "search or enter",
    "search with google",
    "search or type url",
    "搜索或输入",
    "输入网址",
    "输入 web 地址",
    "地址",
)

# Chromium web-content subtree; never descend into it while looking for chrome.
_SKIP_SUBTREES = {"WebView", "ContentsWebView", "RootWebArea"}


def is_browser_process(process: str) -> bool:
    return (process or "").lower() in BROWSER_PROCESSES


class BrowserURLReader:
    """Reads the omnibox URL; all UIA work runs on the shared UIA bus thread.

    The cache holds thread-bound UIA controls, so it is only ever touched from
    that worker thread, and it is dropped whenever the worker is replaced.
    """

    MAX_DEPTH = 11
    MAX_NODES = 1200

    def __init__(self, logger: Optional[logging.Logger] = None):
        self.log = logger or logging.getLogger("focusguard")
        self._auto = None
        self._uia_failed = False
        self._com_initialized = False
        self._cache: Dict[int, object] = {}
        self._cache_gen = -1
        self._retry_after: Dict[int, float] = {}

    def _ensure_uia(self):
        if self._uia_failed:
            return None
        try:
            if not self._com_initialized:
                # COINIT_APARTMENTTHREADED; RPC_E_CHANGED_MODE is harmless.
                ctypes.windll.ole32.CoInitializeEx(None, 0x2)
                self._com_initialized = True
            import uiautomation as auto

            try:
                auto.SetGlobalSearchTimeout(0.35)
            except Exception:
                pass
            self._auto = auto
            return auto
        except Exception as exc:  # pragma: no cover - depends on host COM state
            self._uia_failed = True
            self.log.warning("浏览器地址检测：UI Automation 初始化失败：%s", exc)
            return None

    def _looks_like_omnibox(self, ctrl, ctype: str, name: str, cls: str) -> bool:
        if cls == "OmniboxViewViews":
            return True
        if ctype != "EditControl":
            return False
        low = (name or "").lower()
        return any(h in low for h in _ADDRESS_NAME_HINTS)

    def _find_omnibox(self, hwnd: int):
        auto = self._ensure_uia()
        if auto is None:
            return None
        try:
            root = auto.ControlFromHandle(hwnd)
        except Exception:
            return None
        if root is None:
            return None
        queue = deque([(root, 0)])
        visited = 0
        while queue and visited < self.MAX_NODES:
            ctrl, depth = queue.popleft()
            visited += 1
            try:
                ctype = ctrl.ControlTypeName
                name = ctrl.Name or ""
                cls = (ctrl.ClassName or "").strip()
                if self._looks_like_omnibox(ctrl, ctype, name, cls):
                    return ctrl
                if depth < self.MAX_DEPTH and cls not in _SKIP_SUBTREES:
                    for kid in ctrl.GetChildren():
                        queue.append((kid, depth + 1))
            except Exception:
                continue
        return None

    def _value_of(self, ctrl) -> Optional[str]:
        try:
            vp = ctrl.GetValuePattern()
            if vp is None:
                return None
            value = vp.Value
            if value is None:
                return None
            return str(value).strip()
        except Exception:
            return None

    def _read_now(self, hwnd: int) -> Optional[str]:
        """Must run on the UIA bus worker (see uia_bus)."""
        gen = uia_bus.generation()
        if self._cache_gen != gen:
            self._cache.clear()
            self._cache_gen = gen
        if not hwnd or not winapi.is_window(hwnd):
            self._cache.pop(hwnd, None)
            return None
        ctrl = self._cache.get(hwnd)
        if ctrl is None:
            ctrl = self._find_omnibox(hwnd)
            if ctrl is None:
                return None
            self._cache[hwnd] = ctrl
        value = self._value_of(ctrl)
        if value is None:
            # The control can go stale after a browser update/renderer swap.
            self._cache.pop(hwnd, None)
            ctrl = self._find_omnibox(hwnd)
            if ctrl is None:
                return None
            self._cache[hwnd] = ctrl
            value = self._value_of(ctrl)
        return value

    def read(self, hwnd: int, timeout: float = READ_TIMEOUT_S) -> Optional[str]:
        """Return the current URL shown in the browser's address bar.

        Returns ``None`` when the address bar cannot be read in time; callers
        treat that as "not on the whitelisted page" (or "unknown URL").
        """
        if not hwnd:
            return None
        now = time.monotonic()
        if self._retry_after.get(hwnd, 0.0) > now:
            return None
        try:
            value = uia_bus.call(
                lambda: self._read_now(hwnd), timeout=timeout, label="browser-url"
            )
        except uia_bus.UiaTimeout as exc:
            self._retry_after[hwnd] = time.monotonic() + FAIL_BACKOFF_S
            self.log.debug("读取地址栏超时：%s", exc)
            return None
        except Exception as exc:
            self._retry_after[hwnd] = time.monotonic() + FAIL_BACKOFF_S
            self.log.debug("读取地址栏失败：%s", exc)
            return None
        self._retry_after.pop(hwnd, None)
        return value

    def forget(self, hwnd: Optional[int] = None) -> None:
        def _drop() -> None:
            if hwnd is None:
                self._cache.clear()
            else:
                self._cache.pop(hwnd, None)

        if hwnd is None:
            self._retry_after.clear()
        else:
            self._retry_after.pop(hwnd, None)
        try:
            uia_bus.call(_drop, timeout=0.5, label="browser-forget")
        except Exception:
            self._cache.clear()


def navigate(hwnd: int, url: str) -> bool:
    """Bring a browser window forward and make it load ``url`` again.

    Uses Ctrl+L and Unicode SendInput, so it works regardless of the active
    IME/keyboard layout.  Only used after the user has solved a focus-mode quiz.
    """
    if not hwnd or not winapi.is_window(hwnd):
        return False
    if not winapi.force_foreground(hwnd):
        return False
    time.sleep(0.28)
    winapi.send_key_combo(0x11, 0x4C)  # Ctrl+L focuses the address bar
    time.sleep(0.20)
    winapi.send_unicode_text(url)
    time.sleep(0.12)
    winapi.send_enter()
    time.sleep(0.55)
    return True


def find_browser_window(reader: BrowserURLReader, allowed_url: str, max_windows: int = 10) -> int:
    """Return a visible browser window currently showing ``allowed_url``."""
    checked = 0
    for hwnd, pid, _title in winapi.enum_visible_top_level():
        proc = winapi.process_name(pid)
        if not is_browser_process(proc):
            continue
        checked += 1
        if checked > max_windows:
            break
        url = reader.read(hwnd)
        if url and urls_match(url, allowed_url):
            return hwnd
    return 0


def foreground_browser(reader: BrowserURLReader) -> Tuple[int, str, str]:
    """Return ``(hwnd, url, title)`` if the foreground window is a browser."""
    hwnd = winapi.get_foreground_window()
    if not hwnd:
        return 0, "", ""
    proc = winapi.process_name(winapi.window_pid(hwnd))
    if not is_browser_process(proc):
        return 0, "", ""
    url = reader.read(hwnd)
    if url is None:
        return hwnd, "", winapi.window_text(hwnd)
    return hwnd, url, winapi.window_text(hwnd)
