# -*- coding: utf-8 -*-
"""Small settings dialog for starting a whitelist focus session."""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Optional

from . import winapi
from .focus import MAX_DURATION_MIN, normalize_url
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


class FocusDialog:
    BASE_W = 660
    BASE_H = 558

    def __init__(
        self,
        root: tk.Tk,
        initial_url: str,
        detected_title: str,
        on_start: Callable[[str, int], None],
        on_close: Callable[[], None],
    ):
        self.root = root
        self.on_start = on_start
        self.on_close = on_close
        self._closed = False
        self._scale = self._compute_scale()
        self._fonts: dict = {}
        self.win: Optional[tk.Toplevel] = None
        self.url_var = tk.StringVar(master=root, value=(initial_url or "").strip())
        self.dur_var = tk.StringVar(master=root, value="45")
        self.error_label: Optional[tk.Label] = None
        self._hwnd = 0
        self._build(detected_title)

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

    def _build(self, detected_title: str) -> None:
        s = self._scale
        w, h = self._px(self.BASE_W), self._px(self.BASE_H)
        win = tk.Toplevel(self.root)
        self.win = win
        win.withdraw()
        win.title("开始专注模式 · 专注守卫")
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", self.close)
        win.bind("<Escape>", lambda _e: self.close())
        win.bind("<Return>", lambda _e: self._submit())

        tk.Frame(win, bg=ACCENT, height=self._px(5)).pack(fill="x")
        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=self._px(34), pady=self._px(24))

        row = tk.Frame(body, bg=BG)
        row.pack(fill="x")
        tk.Label(
            row, text="● 专注守卫 · 白名单模式", bg=BG, fg=ACCENT,
            font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")
        tk.Label(
            row, text="FOCUS SESSION", bg=BG, fg=DIM,
            font=self._font("Segoe UI", 8, "bold"),
        ).pack(side="right")

        tk.Label(
            body, text="开始一段只做一件事的专注", bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 19, "bold"), anchor="w",
        ).pack(fill="x", pady=(self._px(10), self._px(6)))
        tk.Label(
            body,
            text=(
                "专注期间，只允许前台停留在下面这个页面。切到别的网页、别的对话、"
                "别的软件，都会立刻弹出乘法题；答对后自动把你送回来。"
            ),
            bg=BG, fg=MUTED, font=self._font("Microsoft YaHei UI", 10),
            anchor="w", justify="left", wraplength=self._px(self.BASE_W - 72),
        ).pack(fill="x", pady=(0, self._px(14)))

        # Whitelist URL card
        card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                        highlightthickness=self._px(1))
        card.pack(fill="x")
        pad = tk.Frame(card, bg=CARD)
        pad.pack(fill="x", padx=self._px(18), pady=self._px(14))
        tk.Label(
            pad, text="白名单页面（唯一允许停留的网址）", bg=CARD, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 10, "bold"), anchor="w",
        ).pack(fill="x")
        tk.Label(
            pad, text="已自动填入当前浏览器地址，也可以粘贴或修改。", bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9), anchor="w",
        ).pack(fill="x", pady=(self._px(3), self._px(8)))
        url_entry = tk.Entry(
            pad, textvariable=self.url_var, bg=INPUT_BG, fg=TEXT,
            insertbackground=ACCENT, relief="flat", bd=0,
            font=self._font("Segoe UI", 11),
            highlightthickness=self._px(2), highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        url_entry.pack(fill="x", ipady=self._px(7), padx=self._px(1))
        try:
            url_entry.selection_range(0, "end")
            url_entry.icursor("end")
        except tk.TclError:
            pass
        hint = "最近检测到的页面：" + (detected_title.strip()[:58] or "（无）")
        tk.Label(
            pad, text=hint, bg=CARD, fg=DIM,
            font=self._font("Microsoft YaHei UI", 9), anchor="w",
        ).pack(fill="x", pady=(self._px(7), 0))

        # Duration row
        dur_row = tk.Frame(body, bg=BG)
        dur_row.pack(fill="x", pady=(self._px(15), 0))
        tk.Label(
            dur_row, text="专注时长（分钟，0 = 不限时）", bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 10, "bold"),
        ).pack(side="left")
        dur_entry = tk.Entry(
            dur_row, textvariable=self.dur_var, width=5, justify="center",
            bg=INPUT_BG, fg=TEXT, insertbackground=ACCENT, relief="flat", bd=0,
            font=self._font("Segoe UI", 12, "bold"),
            highlightthickness=self._px(2), highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        dur_entry.pack(side="left", padx=(self._px(14), self._px(12)), ipady=self._px(3))
        for label, mins in (("25", "25"), ("45", "45"), ("60", "60"), ("90", "90")):
            b = tk.Button(
                dur_row, text=label, command=lambda m=mins: self.dur_var.set(m),
                bg=CARD, fg=MUTED, activebackground="#1E293B", activeforeground=TEXT,
                relief="flat", bd=0, cursor="hand2", highlightthickness=0,
                font=self._font("Segoe UI", 9), padx=self._px(10), pady=self._px(4),
            )
            b.pack(side="left", padx=(0, self._px(6)))

        tk.Label(
            body,
            text="时间到时弹出提醒并结束专注。专注期间仍可用托盘右键提前结束。",
            bg=BG, fg=DIM, font=self._font("Microsoft YaHei UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(self._px(10), 0))

        self.error_label = tk.Label(
            body, text="", bg=BG, fg=DANGER,
            font=self._font("Microsoft YaHei UI", 9), anchor="w", justify="left",
            wraplength=self._px(self.BASE_W - 72),
        )
        self.error_label.pack(fill="x", pady=(self._px(8), 0))

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x", side="bottom", pady=(self._px(10), 0))
        cancel = tk.Button(
            btns, text="取消", command=self.close,
            bg=BG, fg=MUTED, activebackground=CARD, activeforeground=TEXT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
            highlightbackground=BORDER, font=self._font("Microsoft YaHei UI", 10),
            padx=self._px(18), pady=self._px(9),
        )
        cancel.pack(side="left")
        start = tk.Button(
            btns, text="开始专注", command=self._submit,
            bg=ACCENT, fg="#052E16", activebackground=ACCENT_LIGHT,
            activeforeground="#052E16", relief="flat", bd=0, cursor="hand2",
            highlightthickness=0, font=self._font("Microsoft YaHei UI", 11, "bold"),
            padx=self._px(26), pady=self._px(9),
        )
        start.pack(side="right")
        btns.bind("<Return>", lambda _e: self._submit())

        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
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
        win.focus_force()
        url_entry.focus_set()
        if self._hwnd:
            win.after(90, self._bring_to_front)

    def _bring_to_front(self) -> None:
        if self.win is None or self._closed:
            return
        try:
            if self._hwnd:
                winapi.force_foreground(self._hwnd)
            self.win.lift()
            self.win.focus_force()
        except tk.TclError:
            pass

    def _set_error(self, text: str) -> None:
        if self.error_label is not None:
            try:
                self.error_label.configure(text=text)
            except tk.TclError:
                pass

    def _submit(self) -> None:
        if self._closed:
            return
        raw_url = self.url_var.get().strip()
        norm = normalize_url(raw_url)
        if not norm:
            self._set_error("请输入有效的 http/https 网址，例如 https://chat.deepseek.com/a/chat/s/…")
            return
        raw_min = self.dur_var.get().strip()
        if not raw_min.isdigit():
            self._set_error("专注时长请输入 0–240 的整数（0 表示不限时）。")
            return
        minutes = int(raw_min)
        if minutes > MAX_DURATION_MIN:
            self._set_error(f"专注时长最多 {MAX_DURATION_MIN} 分钟；需要更久可以先设 0（不限时）。")
            return
        self._set_error("")
        callback = self.on_start
        url = norm
        self._close_internal(call_close_cb=False)
        try:
            callback(url, minutes)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._close_internal(call_close_cb=True)

    def _close_internal(self, call_close_cb: bool) -> None:
        if self._closed:
            return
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
        if call_close_cb:
            try:
                self.on_close()
            except Exception:
                pass
