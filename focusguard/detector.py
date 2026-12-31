# -*- coding: utf-8 -*-
"""Detect WeChat Channels (视频号) views and close only those views.

Signature verified on Weixin 4.2.1.11 (Windows):
* opening 发现 → 视频号 does not create a top-level window;
* WeChat embeds a visible ``WeChatAppEx.exe`` child window
  (``Chrome_WidgetWin_0``) inside the main ``Weixin.exe`` window;
* that embedded Chromium view exposes a UI Automation subtree containing the
  exact tab label ``视频号`` (or ``Channels`` in English UI) alongside the
  Channels shell (``DiscoverySidePanel`` / ``TabStripRegionView`` /
  ``BrowserContentsContainerView``);
* posting ``WM_CLOSE`` to that child window closes Channels and leaves the
  WeChat main window and chat history untouched.

We only inspect Chromium-class WeChat windows, and only when they are visible.
"""
from __future__ import annotations

import ctypes
import logging
import time
from typing import Callable, Dict, List, Optional, Tuple

from . import uia_bus, winapi

# Exact accessible labels that identify the Channels web app.
CHANNELS_LABELS = {"视频号", "微信视频号", "Channels", "WeChat Channels"}
# The active page title lives inside Chromium's tab strip.  The same Discovery
# shell also lists "视频号" in its side panel while another section (e.g.
# Moments) is active, so a label only counts when it is inside the tab strip.
TAB_REGION_CLASSES = {
    "TabStripRegionView",
    "TabStrip",
    "TabStripScrollContainer",
    "TabStripScrollContentsView",
    "TabStrip::TabDragContextImpl",
    "TabScrollView",
    "TabScrollView::Viewport",
    "FlueTabContainer",
    "DropDownTabRowView",
    "DropDownTabOverlapIcon",
    "DropDownTabOverlapTab",
}
# Shell classes present on the Channels web app window.
CHANNELS_SHELL_CLASSES = {
    "DiscoverySidePanel",
    "TabStripRegionView",
}

SnapshotNode = Tuple[str, str, str, bool]  # (control type, name, class, inside_tab_strip)


def classify_uia_snapshot(nodes: List[SnapshotNode]) -> bool:
    """Return True iff a UIA subtree looks like the Channels web app.

    We require an exact "视频号"/"Channels" label *inside the tab strip* plus
    the Channels/Discovery shell.  This keeps Moments (whose side panel also
    lists "视频号" but whose active tab is "朋友圈") and ordinary articles from
    triggering a false positive.
    """
    has_tab_label = False
    has_shell = False
    for ctype, name, cls, in_tab in nodes:
        if in_tab and ctype in ("TextControl", "TabItemControl", "ButtonControl") and name in CHANNELS_LABELS:
            has_tab_label = True
            if has_shell:
                return True
        if cls in CHANNELS_SHELL_CLASSES:
            has_shell = True
            if has_tab_label:
                return True
    return False


class ChannelsDetector:
    MAX_NODES = 700
    MAX_DEPTH = 28
    # An unresponsive WeChat view must not stall the scanner forever.
    UIA_TIMEOUT_S = 3.0

    def __init__(
        self,
        logger: logging.Logger,
        ttl: float = 0.45,
        uia_factory: Optional[Callable[[], object]] = None,
    ):
        self.log = logger
        self.ttl = ttl
        self._uia_factory = uia_factory
        self._auto = None
        self._uia_failed = False
        self._com_initialized = False
        self._cache: Dict[int, Tuple[float, bool]] = {}
        self._last_unavailable_log = 0.0

    def _note_unavailable(self, exc: Exception) -> None:
        """Make a stalled UIA bus visible instead of silently missing Channels."""
        now = time.monotonic()
        if now - self._last_unavailable_log >= 30.0:
            self._last_unavailable_log = now
            self.log.warning("UI Automation 暂不可用，视频号检测临时降级：%s", exc)

    # -- UI Automation -----------------------------------------------------
    def _ensure_uia(self):
        if self._auto is not None:
            return self._auto
        if self._uia_failed:
            return None
        try:
            if not self._com_initialized:
                # COINIT_APARTMENTTHREADED = 0x2; RPC_E_CHANGED_MODE is harmless.
                ctypes.windll.ole32.CoInitializeEx(None, 0x2)
                self._com_initialized = True
            if self._uia_factory is not None:
                self._auto = self._uia_factory()
            else:
                import uiautomation as auto  # imported lazily on the scanner thread
                try:
                    auto.SetGlobalSearchTimeout(0.4)
                except Exception:
                    pass
                self._auto = auto
        except Exception as exc:  # pragma: no cover - depends on host COM state
            self._uia_failed = True
            self.log.warning("UI Automation 初始化失败，仅启用标题匹配：%s", exc)
        return self._auto

    def _uia_is_channels(self, hwnd: int) -> bool:
        auto = self._ensure_uia()
        if auto is None:
            return False
        ctrl = auto.ControlFromHandle(hwnd)
        if ctrl is None:
            return False
        stack = [(ctrl, 0, False)]
        nodes: List[SnapshotNode] = []
        has_tab_label = False
        has_shell = False
        while stack and len(nodes) < self.MAX_NODES:
            c, depth, parent_in_tab = stack.pop()
            try:
                ctype = auto.ControlTypeNames.get(c.ControlType, str(c.ControlType))
                name = (c.Name or "").strip()
                cls = (c.ClassName or "").strip()
                in_tab = parent_in_tab or cls in TAB_REGION_CLASSES
                nodes.append((ctype, name, cls, in_tab))
                if in_tab and ctype in ("TextControl", "TabItemControl", "ButtonControl") and name in CHANNELS_LABELS:
                    has_tab_label = True
                if cls in CHANNELS_SHELL_CLASSES:
                    has_shell = True
                if has_tab_label and has_shell:
                    self.log.debug("UIA 命中视频号特征 hwnd=%#x nodes=%d", hwnd, len(nodes))
                    return True
                if depth < self.MAX_DEPTH:
                    kids = c.GetChildren()
                    # Reverse-push so traversal order stays top-to-bottom.
                    for kid in reversed(kids):
                        stack.append((kid, depth + 1, in_tab))
            except Exception:
                continue
        return False

    # -- scanning ----------------------------------------------------------
    def scan(self) -> List[dict]:
        candidates = winapi.enum_wechat_candidates()
        if not candidates:
            self._cache.clear()
            return []
        now = time.monotonic()
        alive_handles = set()
        hits: List[dict] = []
        for cand in candidates:
            hwnd = cand.hwnd
            alive_handles.add(hwnd)
            if cand.kind == "title":
                hits.append({"candidate": cand, "method": "window-title"})
                continue
            if not hwnd:
                continue
            cached = self._cache.get(hwnd)
            if cached and now - cached[0] < self.ttl:
                is_channels = cached[1]
                method = "uia-cache"
            else:
                try:
                    is_channels = uia_bus.call(
                        lambda h=hwnd: self._uia_is_channels(h),
                        timeout=self.UIA_TIMEOUT_S,
                        label="channels-uia",
                    )
                except uia_bus.UiaTimeout as exc:
                    self.log.debug("UIA 检查窗口 %#x 超时：%s", hwnd, exc)
                    is_channels = False
                except uia_bus.UiaUnavailable as exc:
                    self._note_unavailable(exc)
                    is_channels = False
                except Exception as exc:
                    self.log.debug("UIA 检查窗口 %#x 失败：%s", hwnd, exc)
                    is_channels = False
                self._cache[hwnd] = (now, is_channels)
                method = "uia"
            if is_channels:
                hits.append({"candidate": cand, "method": method})
        # Drop cache entries for windows that vanished.
        for hwnd in list(self._cache):
            if hwnd not in alive_handles:
                self._cache.pop(hwnd, None)
        return hits

    def block(self, hits: List[dict]) -> List[dict]:
        """Close every hit; returns per-hit results for logging/notification."""
        results = []
        for hit in hits:
            cand = hit["candidate"]
            started = time.monotonic()
            closed = False
            if winapi.is_alive_visible(cand.hwnd):
                closed = winapi.close_channels_window(cand.hwnd)
            else:
                closed = True
            elapsed_ms = int((time.monotonic() - started) * 1000)
            result = {
                "hwnd": cand.hwnd,
                "process": cand.process,
                "class": cand.cls,
                "title": cand.title or "(embedded view)",
                "method": hit["method"],
                "closed": closed,
                "elapsed_ms": elapsed_ms,
            }
            results.append(result)
            if closed:
                self.log.info(
                    "已关闭视频号窗口 hwnd=%#x process=%s class=%s 方法=%s 耗时=%dms",
                    cand.hwnd, cand.process, cand.cls, hit["method"], elapsed_ms,
                )
            else:
                self.log.warning(
                    "视频号窗口未能关闭 hwnd=%#x process=%s class=%s 耗时=%dms",
                    cand.hwnd, cand.process, cand.cls, elapsed_ms,
                )
        return results
