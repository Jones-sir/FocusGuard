# -*- coding: utf-8 -*-
"""Click-to-pick helpers for the daily-mode settings window.

Typing ``C:\\Program Files\\...\\app.exe`` or a whole URL by hand is slow, so
each list card in the settings window gets two shortcut buttons:

* programs: pick running apps from a searchable list, or browse for an .exe;
* URLs: pick the address shown in an open browser window, or paste from the
  clipboard.

The pure helpers at the top (``list_running_apps``, ``list_browser_windows``,
``read_browser_page_urls``, ``extract_urls``, ``site_rule_url``) do no Tk work
and are unit-tested directly.
"""
from __future__ import annotations

import os
import re
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlsplit

from . import winapi
from .browser import BrowserURLReader, is_browser_process
from .daily import is_system_exempt_process
from .focus import display_url, normalize_url
from .popup import (
    ACCENT,
    ACCENT_LIGHT,
    BG,
    BORDER,
    CARD,
    DANGER,
    DIM,
    INPUT_BG,
    MUTED,
    TEXT,
)

# Trailing punctuation that often sticks to a URL copied out of a message.
_URL_TRIM = "\"'<>()[]{}.,;:!?，。；：！？）】》」』、"
# File extensions that look like a TLD but are almost never a website.
_FILE_LIKE_TLDS = frozenset({
    "exe", "py", "pyc", "txt", "md", "json", "log", "ini", "cfg", "dll", "sys",
    "bat", "cmd", "ps1", "js", "ts", "css", "html", "htm", "xml", "yml", "yaml",
    "png", "jpg", "jpeg", "gif", "webp", "bmp", "svg", "pdf", "doc", "docx",
    "xls", "xlsx", "ppt", "pptx", "zip", "rar", "7z", "tar", "gz", "mp3", "mp4",
    "avi", "mkv", "mov", "wav", "csv", "lnk",
})


# -- pure helpers ------------------------------------------------------------

def list_running_apps(exclude_pid: Optional[int] = None) -> List[Tuple[str, str]]:
    """Return ``(process_name, window_title)`` for each visible running app.

    One entry per process name (the first window with a non-empty title wins),
    sorted by process name.  Shell chrome, system host processes and our own
    process are left out.
    """
    own = os.getpid() if exclude_pid is None else exclude_pid
    seen: Dict[str, str] = {}
    try:
        rows = winapi.enum_visible_top_level()
    except Exception:
        return []
    for hwnd, pid, title in rows:
        title = (title or "").strip()
        if not title or pid == own:
            continue
        try:
            if winapi.is_shell_chrome_window(hwnd):
                continue
        except Exception:
            continue
        proc = (winapi.process_name(pid) or "").strip().lower()
        if not proc or is_system_exempt_process(proc):
            continue
        if proc not in seen:
            seen[proc] = title
    return sorted(seen.items(), key=lambda kv: kv[0])


def list_browser_windows(max_windows: int = 8) -> List[Tuple[int, str, str]]:
    """Return ``(hwnd, process_name, title)`` for visible browser windows."""
    out: List[Tuple[int, str, str]] = []
    seen = set()
    try:
        rows = winapi.enum_visible_top_level()
    except Exception:
        return out
    for hwnd, pid, title in rows:
        title = (title or "").strip()
        if not title or hwnd in seen:
            continue
        proc = (winapi.process_name(pid) or "").strip().lower()
        if not is_browser_process(proc):
            continue
        seen.add(hwnd)
        out.append((hwnd, proc, title))
        if len(out) >= max_windows:
            break
    return out


def read_browser_page_urls(
    windows: Sequence[Tuple[int, str, str]],
    reader: Optional[BrowserURLReader] = None,
    timeout: float = 0.9,
) -> List[Tuple[str, str, str]]:
    """Return ``(normalized_url, title, process_name)`` for readable windows."""
    if reader is None:
        reader = BrowserURLReader()
    rows: List[Tuple[str, str, str]] = []
    for hwnd, proc, title in windows:
        try:
            url = reader.read(hwnd, timeout=timeout)
        except Exception:
            url = None
        if not url:
            continue
        normalized = normalize_url(url)
        if normalized:
            rows.append((normalized, title, proc))
    return rows


def extract_urls(text: str) -> List[str]:
    """Valid http(s) URLs found in clipboard text, normalized and de-duplicated.

    Whitespace-separated tokens are split further at any non-ASCII character
    so a link glued to Chinese prose (``看这个（https://...），还有``) still
    comes out clean.  Tokens that merely contain dots (``1.2``, ``v1.3.0``) or
    filenames (``setup.exe``) are ignored; bare hosts need an alphabetic TLD
    of at least two letters.
    """
    out: List[str] = []
    seen = set()

    def add(candidate: str, has_scheme: bool) -> None:
        token = candidate.strip().strip(_URL_TRIM).strip()
        if not token:
            return
        normalized = normalize_url(token)
        if not normalized:
            return
        if not has_scheme:
            host = (urlsplit(normalized).hostname or "").strip(".")
            if "." not in host:
                return
            tld = host.rsplit(".", 1)[-1]
            if len(tld) < 2 or not tld.isalpha() or tld in _FILE_LIKE_TLDS:
                return
        if normalized not in seen:
            seen.add(normalized)
            out.append(normalized)

    for raw in (text or "").split():
        for chunk in re.split(r"[^\x21-\x7e]+", raw):
            if not chunk:
                continue
            if "://" in chunk:
                add(chunk, True)
            elif "." in chunk:
                add(chunk, False)
    return out


def site_rule_url(url: str) -> str:
    """Reduce a page URL to the bare host used as a "whole site" rule.

    ``https://www.bilibili.com/video/BV1xx?p=1`` → ``bilibili.com``.  A leading
    ``www.`` is dropped so the rule also covers the bare domain and subdomains.
    """
    normalized = normalize_url(url)
    if not normalized:
        return ""
    host = (urlsplit(normalized).hostname or "").lower()
    if not host or "." not in host or any(ch.isspace() for ch in host):
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


# -- Tk dialogs ----------------------------------------------------------------

class _PickerBase:
    """Shared dark-themed modal picker: heading, list, status line, footer."""

    BASE_W = 560

    def __init__(
        self,
        root: tk.Tk,
        parent_win: Optional[tk.Toplevel],
        *,
        title: str,
        heading: str,
        hint: str,
        on_choose: Callable[[List[str]], None],
        on_close: Optional[Callable[[], None]] = None,
    ):
        self.root = root
        self.parent_win = parent_win
        self.on_choose = on_choose
        self.on_close = on_close
        self._closed = False
        self._scale = self._compute_scale()
        self._fonts: Dict[tuple, tkfont.Font] = {}
        self._values: List[str] = []
        self._hwnd = 0
        self.win: Optional[tk.Toplevel] = None
        self.listbox: Optional[tk.Listbox] = None
        self.status_label: Optional[tk.Label] = None
        self.top_slot: Optional[tk.Frame] = None
        self._build(heading, hint, title)
        self._populate()
        self._show()

    # -- helpers -----------------------------------------------------------
    def _px(self, value: float) -> int:
        return max(1, int(round(value * self._scale)))

    def _font(self, name: str, size: int, weight: str = "normal"):
        key = (name, size, weight)
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(self.root, family=name, size=size, weight=weight)
        return self._fonts[key]

    def _compute_scale(self) -> float:
        try:
            scale = float(self.root.winfo_fpixels("1i")) / 96.0
        except Exception:
            scale = 1.0
        return max(1.0, min(2.0, round(scale, 2)))

    # -- layout ------------------------------------------------------------
    def _build(self, heading: str, hint: str, title: str) -> None:
        w = self._px(self.BASE_W)
        win = tk.Toplevel(self.root)
        self.win = win
        win.withdraw()
        win.title(title)
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        if self.parent_win is not None:
            try:
                win.transient(self.parent_win)
            except tk.TclError:
                pass
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        win.bind("<Escape>", lambda _e: self.cancel())
        win.bind("<Return>", lambda _e: self.confirm())
        win.bind("<KP_Enter>", lambda _e: self.confirm())

        tk.Frame(win, bg=ACCENT, height=self._px(5)).pack(fill="x")
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=self._px(24), pady=self._px(16))

        tk.Label(
            body, text="● 日常模式 · 选择", bg=BG, fg=ACCENT,
            font=self._font("Microsoft YaHei UI", 9, "bold"), anchor="w",
        ).pack(fill="x")
        tk.Label(
            body, text=heading, bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 14, "bold"), anchor="w",
        ).pack(fill="x", pady=(self._px(4), self._px(3)))
        tk.Label(
            body, text=hint, bg=BG, fg=MUTED,
            font=self._font("Microsoft YaHei UI", 9), anchor="w", justify="left",
            wraplength=w - self._px(48),
        ).pack(fill="x", pady=(0, self._px(8)))

        self.top_slot = tk.Frame(body, bg=BG)
        self.top_slot.pack(fill="x")

        card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                        highlightthickness=self._px(1))
        card.pack(fill="x")
        pad = tk.Frame(card, bg=CARD)
        pad.pack(fill="both", expand=True, padx=self._px(8), pady=self._px(8))

        self.listbox = tk.Listbox(
            pad, height=11, selectmode="extended", exportselection=False,
            bg=INPUT_BG, fg=TEXT, selectbackground=ACCENT, selectforeground="#052E16",
            relief="flat", bd=0, highlightthickness=self._px(1),
            highlightbackground=BORDER, highlightcolor=ACCENT,
            font=self._font("Microsoft YaHei UI", 10), activestyle="none",
        )
        scroll = tk.Scrollbar(
            pad, orient="vertical", command=self.listbox.yview,
            bg=CARD, troughcolor=BG, activebackground=MUTED, relief="flat",
            bd=0, width=self._px(10), highlightthickness=0,
        )
        self.listbox.configure(yscrollcommand=scroll.set)
        self.listbox.pack(side="left", fill="both", expand=True,
                          padx=(self._px(2), 0), pady=self._px(2))
        scroll.pack(side="right", fill="y")
        self.listbox.bind("<Double-Button-1>", self._on_double_click)

        self.status_label = tk.Label(
            body, text="", bg=BG, fg=MUTED, anchor="w", justify="left",
            font=self._font("Microsoft YaHei UI", 9),
            wraplength=w - self._px(48),
        )
        self.status_label.pack(fill="x", pady=(self._px(7), self._px(4)))

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x", pady=(self._px(4), 0))
        self.foot_left = tk.Frame(btns, bg=BG)
        self.foot_left.pack(side="left")
        tk.Button(
            btns, text="添加所选", command=self.confirm,
            bg=ACCENT, fg="#052E16", activebackground=ACCENT_LIGHT,
            activeforeground="#052E16", relief="flat", bd=0, cursor="hand2",
            highlightthickness=0, font=self._font("Microsoft YaHei UI", 10, "bold"),
            padx=self._px(22), pady=self._px(8),
        ).pack(side="right")
        tk.Button(
            btns, text="取消", command=self.cancel,
            bg=BG, fg=MUTED, activebackground=CARD, activeforeground=TEXT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
            highlightbackground=BORDER, font=self._font("Microsoft YaHei UI", 10),
            padx=self._px(16), pady=self._px(8),
        ).pack(side="right", padx=(0, self._px(8)))

    def _show(self) -> None:
        win = self.win
        if win is None:
            return
        w = self._px(self.BASE_W)
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        win.update_idletasks()
        h = win.winfo_reqheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - self._px(10))
        win.geometry(f"{w}x{h}+{x}+{y}")
        win.deiconify()
        win.update_idletasks()
        try:
            self._hwnd = winapi.get_root_window(win.winfo_id())
        except Exception:
            self._hwnd = 0
        try:
            win.grab_set()
        except tk.TclError:
            pass
        try:
            win.focus_force()
        except tk.TclError:
            pass
        if self._hwnd:
            win.after(60, self._bring_to_front)
        if self.listbox is not None:
            self.listbox.focus_set()

    def _bring_to_front(self) -> None:
        if self.win is None or self._closed:
            return
        try:
            if self._hwnd:
                winapi.force_foreground(self._hwnd)
            self.win.lift()
            self.win.focus_force()
            if self.listbox is not None:
                self.listbox.focus_set()
        except tk.TclError:
            pass

    # -- subclass hooks ----------------------------------------------------
    def _populate(self) -> None:
        """Fill the list; overridden by subclasses."""

    def _transform(self, values: List[str]) -> List[str]:
        return list(values)

    # -- list handling -----------------------------------------------------
    def set_items(
        self,
        values: Sequence[str],
        labels: Sequence[str],
        status: str = "",
        error: bool = False,
    ) -> None:
        self._values = list(values)
        if self.listbox is not None:
            self.listbox.delete(0, "end")
            for label in labels:
                self.listbox.insert("end", label)
        if status:
            self._set_status(status, error=error)

    def _set_status(self, text: str, error: bool = False) -> None:
        if self.status_label is not None:
            try:
                self.status_label.configure(text=text, fg=DANGER if error else MUTED)
            except tk.TclError:
                pass

    def _on_double_click(self, event) -> None:
        if self.listbox is None:
            return
        idx = self.listbox.nearest(event.y)
        if 0 <= idx < len(self._values):
            self.listbox.selection_clear(0, "end")
            self.listbox.selection_set(idx)
            self.confirm()

    # -- results -----------------------------------------------------------
    def confirm(self) -> None:
        if self._closed or self.listbox is None:
            return
        indexes = [i for i in self.listbox.curselection() if 0 <= i < len(self._values)]
        if not indexes:
            self._set_status("请先在列表里选择一个项目（按住 Ctrl 可多选）。", error=True)
            return
        values = self._transform([self._values[i] for i in indexes])
        if not values:
            return
        self._finish(values)

    def cancel(self) -> None:
        if self._closed:
            return
        self._teardown()
        self._fire_close()

    def force_close(self) -> None:
        """Tear down without treating it as a user choice."""
        if self._closed:
            return
        self._teardown()

    def _finish(self, values: List[str]) -> None:
        if self._closed:
            return
        self._teardown()
        self._fire_close()
        try:
            self.on_choose(values)
        except Exception:
            pass

    def _teardown(self) -> None:
        self._closed = True
        win = self.win
        self.win = None
        if win is not None:
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass
        pw = self.parent_win
        if pw is not None:
            try:
                if bool(pw.winfo_exists()):
                    pw.grab_set()
                    pw.lift()
                    pw.focus_force()
            except Exception:
                pass

    def _fire_close(self) -> None:
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                pass


class AppPickerDialog(_PickerBase):
    """Searchable list of running applications; multi-select supported."""

    def __init__(
        self,
        root: tk.Tk,
        parent_win: Optional[tk.Toplevel],
        apps: Sequence[Tuple[str, str]],
        on_choose: Callable[[List[str]], None],
        on_close: Optional[Callable[[], None]] = None,
    ):
        self._apps: List[Tuple[str, str]] = list(apps)
        self._filtered: List[Tuple[str, str]] = []
        self.query_var: Optional[tk.StringVar] = None
        self.filter_entry: Optional[tk.Entry] = None
        super().__init__(
            root, parent_win,
            title="选择应用 · 专注守卫",
            heading="选择正在运行的应用",
            hint="点选（按住 Ctrl 可多选）后按“添加所选”；加入名单的是程序名（如 weixin.exe），与任务管理器里看到的一致。",
            on_choose=on_choose, on_close=on_close,
        )

    def _populate(self) -> None:
        assert self.top_slot is not None
        row = tk.Frame(self.top_slot, bg=BG)
        row.pack(fill="x", pady=(0, self._px(8)))
        tk.Label(
            row, text="搜索", bg=BG, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, self._px(7)))
        self.query_var = tk.StringVar(master=self.root, value="")
        self.filter_entry = tk.Entry(
            row, textvariable=self.query_var, bg=INPUT_BG, fg=TEXT,
            insertbackground=ACCENT, relief="flat", bd=0, width=34,
            font=self._font("Microsoft YaHei UI", 10),
            highlightthickness=self._px(1), highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        self.filter_entry.pack(side="left", ipady=self._px(4))
        tk.Label(
            row, text="可搜程序名或窗口标题", bg=BG, fg=DIM,
            font=self._font("Microsoft YaHei UI", 8),
        ).pack(side="left", padx=(self._px(8), 0))
        self.query_var.trace_add("write", self._refilter)
        tk.Button(
            self.foot_left, text="浏览程序文件…", command=self._browse,
            bg=BG, fg=ACCENT_LIGHT, activebackground="#1E293B",
            activeforeground=ACCENT_LIGHT, relief="flat", bd=0, cursor="hand2",
            highlightthickness=self._px(1), highlightbackground=BORDER,
            font=self._font("Microsoft YaHei UI", 9),
            padx=self._px(10), pady=self._px(7),
        ).pack(side="left")
        self._refilter()

    def _browse(self) -> None:
        if self._closed or self.win is None:
            return
        try:
            path = filedialog.askopenfilename(
                parent=self.win,
                title="选择程序",
                filetypes=[("应用程序", "*.exe"), ("所有文件", "*.*")],
            )
        except Exception:
            path = ""
        if not path:
            return
        name = os.path.basename(str(path)).strip().lower()
        if name:
            self._finish([name])

    def _refilter(self, *_args) -> None:
        query = (self.query_var.get() if self.query_var else "").strip().lower()
        if query:
            items = [
                (p, t) for p, t in self._apps
                if query in p.lower() or query in t.lower()
            ]
        else:
            items = list(self._apps)
        self._filtered = items
        labels = [f"{p}    ·    {t}" for p, t in items]
        values = [p for p, _t in items]
        if not self._apps:
            self.set_items(
                [], [],
                "没有找到正在运行的应用；点左下角“浏览程序文件…”直接选一个 exe。",
                error=True,
            )
            return
        if not items:
            self.set_items(
                [], [],
                f"没有匹配“{query}”的应用。可清空搜索，或点左下角“浏览程序文件…”。",
                error=True,
            )
            return
        status = (
            f"共 {len(self._apps)} 个正在运行的应用，显示 {len(items)} 个。"
            if len(items) != len(self._apps)
            else f"共 {len(self._apps)} 个正在运行的应用。"
        )
        self.set_items(values, labels, status)

    def _transform(self, values: List[str]) -> List[str]:
        out: List[str] = []
        for proc in values:
            name = (proc or "").strip().lower()
            if name and name not in out:
                out.append(name)
        return out


class UrlPickerDialog(_PickerBase):
    """Addresses of open browser windows, loaded off the UI thread."""

    def __init__(
        self,
        root: tk.Tk,
        parent_win: Optional[tk.Toplevel],
        on_choose: Callable[[List[str]], None],
        on_close: Optional[Callable[[], None]] = None,
    ):
        self._rows: List[Tuple[str, str, str]] = []
        self._load_done = threading.Event()
        self._loaded = False
        self.site_var: Optional[tk.BooleanVar] = None
        super().__init__(
            root, parent_win,
            title="选择网址 · 专注守卫",
            heading="从已打开的浏览器窗口选择网址",
            hint="读取各浏览器窗口当前地址栏里的网址；点选（按住 Ctrl 可多选）后按“添加所选”。",
            on_choose=on_choose, on_close=on_close,
        )

    def _populate(self) -> None:
        assert self.top_slot is not None
        self.site_var = tk.BooleanVar(master=self.root, value=True)
        tk.Checkbutton(
            self.top_slot,
            text="只匹配整个网站（只保留域名，如 bilibili.com；不勾选则只匹配这一个页面）",
            variable=self.site_var, bg=BG, fg=MUTED, activebackground=BG,
            activeforeground=TEXT, selectcolor=INPUT_BG, highlightthickness=0, bd=0,
            font=self._font("Microsoft YaHei UI", 9), anchor="w", justify="left",
            cursor="hand2",
        ).pack(fill="x", pady=(0, self._px(8)))
        self._set_status("正在读取已打开浏览器窗口的地址…")
        self._start_load()
        self._poll()

    def _start_load(self) -> None:
        try:
            windows = list_browser_windows()
        except Exception:
            windows = []

        def work() -> None:
            try:
                rows = read_browser_page_urls(windows)
            except Exception:
                rows = []
            self._rows = rows
            self._load_done.set()

        threading.Thread(
            target=work, name="focusguard-url-pick", daemon=True,
        ).start()

    def _poll(self) -> None:
        if self._closed:
            return
        if not self._load_done.is_set():
            try:
                self.root.after(120, self._poll)
            except Exception:
                pass
            return
        if self._loaded:
            return
        self._loaded = True
        self._fill_rows(self._rows)

    def _fill_rows(self, rows: Sequence[Tuple[str, str, str]]) -> None:
        if self._closed:
            return
        values = [url for url, _t, _p in rows]
        labels = [
            f"{display_url(url, 46)}    ·    {title[:30]}"
            for url, title, _proc in rows
        ]
        if rows:
            status = f"读到 {len(rows)} 个页面；按 Ctrl 可多选。"
        else:
            status = "没有读到浏览器地址（可能现在没有打开浏览器窗口）。可以在设置框里手动输入，或用“粘贴剪贴板”。"
        self.set_items(values, labels, status, error=not rows)

    def _transform(self, values: List[str]) -> List[str]:
        site_only = bool(self.site_var.get()) if self.site_var is not None else True
        out: List[str] = []
        for url in values:
            value = site_rule_url(url) if site_only else normalize_url(url)
            if value and value not in out:
                out.append(value)
        return out

    def _teardown(self) -> None:
        super()._teardown()
        self._load_done.set()
