# -*- coding: utf-8 -*-
"""In-app modal confirmation dialog (Tk), replacing native MessageBoxW.

The native message box was created on the tray thread; while the tray overflow
flyout was open, the focus monitor could mistake it for leaving the whitelist
and raise the quiz popup, which then stole focus from the message box and made
its buttons unclickable.  This Tk dialog runs on the main thread, is tracked by
the app as an app-owned modal (pausing deviation detection), and cooperates
with the quiz popup instead of fighting it for focus.
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Optional

from . import winapi
from .popup import (
    ACCENT,
    ACCENT_LIGHT,
    BG,
    BORDER,
    CARD,
    DANGER,
    DIM,
    MUTED,
    TEXT,
)


class ConfirmDialog:
    BASE_W = 540

    def __init__(
        self,
        root: tk.Tk,
        *,
        eyebrow: str,
        title: str,
        message: str,
        yes_text: str,
        no_text: str,
        on_yes: Callable[[], None],
        on_no: Optional[Callable[[], None]] = None,
        on_close: Optional[Callable[[], None]] = None,
        danger: bool = False,
    ):
        self.root = root
        self.on_yes = on_yes
        self.on_no = on_no
        self.on_close = on_close
        self.eyebrow = eyebrow
        self.title_text = title
        self.message = message
        self.yes_text = yes_text
        self.no_text = no_text
        self.danger = danger

        self._closed = False
        self._result: Optional[bool] = None
        self._scale = self._compute_scale()
        self._fonts: dict = {}
        self._hwnd = 0
        self.win: Optional[tk.Toplevel] = None
        self._build()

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

    def _build(self) -> None:
        w = self._px(self.BASE_W)
        win = tk.Toplevel(self.root)
        self.win = win
        win.withdraw()
        win.title("专注守卫")
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        win.protocol("WM_DELETE_WINDOW", self.cancel)
        win.bind("<Escape>", lambda _e: self.cancel())
        # Safe default: Enter counts as "否，继续", never as the destructive choice.
        win.bind("<Return>", lambda _e: self.cancel())
        win.bind("<KP_Enter>", lambda _e: self.cancel())

        tk.Frame(win, bg=DANGER if self.danger else ACCENT, height=self._px(5)).pack(fill="x")

        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True, padx=self._px(28), pady=self._px(22))

        tk.Label(
            body, text=self.eyebrow, bg=BG, fg=DANGER if self.danger else ACCENT,
            font=self._font("Microsoft YaHei UI", 9, "bold"), anchor="w",
        ).pack(fill="x")

        tk.Label(
            body, text=self.title_text, bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 16, "bold"), anchor="w", justify="left",
            wraplength=w - self._px(56),
        ).pack(fill="x", pady=(self._px(10), self._px(8)))

        card = tk.Frame(body, bg=CARD, highlightbackground="#1E293B",
                        highlightthickness=self._px(1))
        card.pack(fill="x")
        tk.Label(
            card, text=self.message, bg=CARD, fg=MUTED,
            font=self._font("Microsoft YaHei UI", 10), anchor="w", justify="left",
            wraplength=w - self._px(92),
        ).pack(fill="x", padx=self._px(16), pady=self._px(13))

        btns = tk.Frame(body, bg=BG)
        btns.pack(fill="x", pady=(self._px(18), 0))

        no_btn = tk.Button(
            btns, text=self.no_text, command=self.cancel,
            bg=CARD, fg=TEXT, activebackground="#1E293B", activeforeground=TEXT,
            relief="flat", bd=0, cursor="hand2", highlightthickness=self._px(1),
            highlightbackground=BORDER, font=self._font("Microsoft YaHei UI", 10, "bold"),
            padx=self._px(20), pady=self._px(9),
        )
        no_btn.pack(side="right")
        yes_btn = tk.Button(
            btns, text=self.yes_text, command=self.confirm,
            bg="#7F1D1D" if self.danger else ACCENT,
            fg="#FEE2E2" if self.danger else "#052E16",
            activebackground="#991B1B" if self.danger else ACCENT_LIGHT,
            activeforeground="#FEE2E2" if self.danger else "#052E16",
            relief="flat", bd=0, cursor="hand2", highlightthickness=0,
            font=self._font("Microsoft YaHei UI", 10, "bold"),
            padx=self._px(22), pady=self._px(9),
        )
        yes_btn.pack(side="right", padx=(0, self._px(10)))
        self.yes_button = yes_btn
        self.no_button = no_btn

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
        no_btn.focus_set()
        if self._hwnd:
            win.after(60, self._bring_to_front)

    def _bring_to_front(self) -> None:
        if self.win is None or self._closed:
            return
        try:
            if self._hwnd:
                winapi.force_foreground(self._hwnd)
            self.win.lift()
            self.win.focus_force()
            if self.no_button is not None:
                self.no_button.focus_set()
        except tk.TclError:
            pass

    # -- results -----------------------------------------------------------
    def confirm(self) -> None:
        self._finish(True)

    def cancel(self) -> None:
        self._finish(False)

    def _finish(self, yes: bool) -> None:
        if self._closed:
            return
        self._closed = True
        self._result = yes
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
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                pass
        callback = self.on_yes if yes else self.on_no
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def force_close(self) -> None:
        """Tear down without treating it as a user answer."""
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
        if self.on_close is not None:
            try:
                self.on_close()
            except Exception:
                pass
