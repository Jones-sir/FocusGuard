# -*- coding: utf-8 -*-
"""Animated small prompt line for the daily-mode entry quiz.

Two effects (configurable in daily settings):
* ``pop``   – characters pop in one by one (bigger → settle);
* ``sweep`` – a highlighter bar sweeps left → right behind the characters.
Modes: ``full`` (pop + sweep), ``pop``, ``sweep``, ``off`` (static).
Speeds: ``slow``, ``normal``, ``fast``.

The widget is a self-contained Tk canvas so it can also be reused as the
settings-dialog preview.
"""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, List, Optional

POP_MS = {"slow": 125, "normal": 80, "fast": 48}
SETTLE_MS = {"slow": 70, "normal": 45, "fast": 28}
SWEEP_STEP_MS = {"slow": 92, "normal": 58, "fast": 34}

DEFAULT_BG = "#0B1220"
TEXT_COLOR = "#F8FAFC"
ACCENT = "#22C55E"
ACCENT_LIGHT = "#4ADE80"
DIM = "#64748B"
HIGHLIGHT_FG = "#052E16"


class AnimatedPrompt(tk.Canvas):
    def __init__(
        self,
        parent,
        text: str,
        *,
        mode: str = "full",
        speed: str = "normal",
        bg: str = DEFAULT_BG,
        font_family: str = "Microsoft YaHei UI",
        font_size: int = 12,
        on_done: Optional[Callable[[], None]] = None,
    ):
        self._text = text or ""
        self.mode = mode if mode in ("full", "pop", "sweep", "off") else "full"
        self.speed = speed if speed in POP_MS else "normal"
        self._on_done = on_done
        self._alive = True
        self._after_ids: List[str] = []
        self._char_items: List[int] = []
        self._char_boxes: List[tuple] = []
        self._bar_item: Optional[int] = None
        self._highlighted: List[bool] = []
        self._done_fired = False

        self._font_base = tkfont.Font(family=font_family, size=font_size, weight="bold")
        self._font_big = tkfont.Font(family=font_family, size=font_size + 6, weight="bold")
        line_h = self._font_base.metrics("linespace")
        pad_x = 10
        pad_y = 9
        widths = [self._font_base.measure(ch) for ch in self._text] or [0]
        self._char_widths = widths
        total_w = sum(widths)
        self._pad_x = pad_x
        self._pad_y = pad_y
        self._line_h = line_h
        self._total_w = total_w
        canvas_w = total_w + pad_x * 2 + 12
        canvas_h = line_h + pad_y * 2 + 8
        super().__init__(
            parent, width=canvas_w, height=canvas_h,
            bg=bg, highlightthickness=0, bd=0, takefocus=0,
        )
        self._y_mid = pad_y + 4 + line_h // 2

        # Pre-create the highlight bar behind the text (kept hidden until used).
        self._bar_item = self.create_rectangle(
            pad_x - 4, pad_y - 1, pad_x - 4, pad_y + 2 + line_h,
            fill=ACCENT, outline="", state="hidden",
        )
        x = pad_x
        for ch, w in zip(self._text, widths):
            cx = x + w / 2.0
            item = self.create_text(
                cx, self._y_mid, text=ch, font=self._font_base,
                fill=TEXT_COLOR, anchor="center", state="hidden",
            )
            self._char_items.append(item)
            self._char_boxes.append((x, x + w, cx))
            self._highlighted.append(False)
            x += w
        self.bind("<Destroy>", self._on_destroy)

    # -- public API ----------------------------------------------------------
    def play(self) -> None:
        """(Re)start the animation from the beginning."""
        if not self._alive:
            return
        self._cancel_timers()
        self._done_fired = False
        for item in self._char_items:
            self.itemconfigure(item, state="hidden", font=self._font_base, fill=TEXT_COLOR)
        if self._bar_item is not None:
            self.itemconfigure(self._bar_item, state="hidden")
        self._highlighted = [False] * len(self._char_items)

        if self.mode == "off" or not self._char_items:
            for item in self._char_items:
                self.itemconfigure(item, state="normal", fill=ACCENT_LIGHT)
            self._fire_done()
            return

        if self.mode == "sweep":
            for item in self._char_items:
                self.itemconfigure(item, state="normal", fill=DIM)
            self._schedule(90, self._start_sweep)
            return

        # pop phase (modes: pop, full)
        pop_ms = POP_MS[self.speed]
        settle = SETTLE_MS[self.speed]
        for idx, item in enumerate(self._char_items):
            self._schedule(idx * pop_ms, lambda i=idx: self._pop_char(i, settle))
        total_pop = max(0, (len(self._char_items) - 1) * pop_ms) + settle
        if self.mode == "full":
            self._schedule(total_pop + 110, self._start_sweep)
        else:
            self._schedule(total_pop + 40, self._finish_pop_only)

    def cancel(self) -> None:
        self._cancel_timers()

    # -- animation steps -----------------------------------------------------
    def _schedule(self, ms: int, fn: Callable[[], None]) -> None:
        if not self._alive:
            return
        def guarded():
            if self._alive:
                fn()
        try:
            aid = self.after(ms, guarded)
        except Exception:
            return
        self._after_ids.append(aid)

    def _cancel_timers(self) -> None:
        for aid in self._after_ids:
            try:
                self.after_cancel(aid)
            except Exception:
                pass
        self._after_ids.clear()

    def _pop_char(self, idx: int, settle_ms: int) -> None:
        if not self._alive:
            return
        item = self._char_items[idx]
        try:
            self.itemconfigure(
                item, state="normal", font=self._font_big, fill=ACCENT_LIGHT,
            )
            self.coords(item, self._char_boxes[idx][2], self._y_mid - 2)
        except tk.TclError:
            return
        def settle():
            if not self._alive:
                return
            try:
                self.itemconfigure(item, font=self._font_base, fill=TEXT_COLOR)
                self.coords(item, self._char_boxes[idx][2], self._y_mid)
            except tk.TclError:
                pass
        self._schedule(settle_ms, settle)

    def _start_sweep(self) -> None:
        if not self._alive:
            return
        if self._bar_item is None:
            return
        step_ms = SWEEP_STEP_MS[self.speed]
        # Sweep the full text width in n steps (one step per character + 1).
        steps = max(4, len(self._char_items) + 1)
        total_ms = step_ms * steps
        t0 = self._now_ms()

        def frame():
            if not self._alive:
                return
            elapsed = self._now_ms() - t0
            p = min(1.0, max(0.0, elapsed / float(total_ms)))
            left = self._pad_x - 4
            full_w = self._total_w + 8
            right = left + full_w * p
            try:
                self.itemconfigure(self._bar_item, state="normal")
                self.coords(
                    self._bar_item, left, self._pad_y - 1, right, self._pad_y + 2 + self._line_h,
                )
            except tk.TclError:
                return
            for idx, (x0, x1, cx) in enumerate(self._char_boxes):
                if not self._highlighted[idx] and right >= cx:
                    self._highlighted[idx] = True
                    try:
                        self.itemconfigure(self._char_items[idx], fill=HIGHLIGHT_FG)
                    except tk.TclError:
                        pass
            if p < 1.0:
                self._schedule(16, frame)
            else:
                # Snap: ensure every character ends highlighted.
                for idx, item in enumerate(self._char_items):
                    if not self._highlighted[idx]:
                        self._highlighted[idx] = True
                        try:
                            self.itemconfigure(item, fill=HIGHLIGHT_FG)
                        except tk.TclError:
                            pass
                self._fire_done()

        frame()

    def _finish_pop_only(self) -> None:
        if not self._alive:
            return
        for item in self._char_items:
            try:
                self.itemconfigure(item, fill=ACCENT_LIGHT, font=self._font_base)
            except tk.TclError:
                pass
        self._fire_done()

    def _fire_done(self) -> None:
        if self._done_fired:
            return
        self._done_fired = True
        if self._on_done is not None:
            try:
                self._on_done()
            except Exception:
                pass

    @staticmethod
    def _now_ms() -> int:
        import time
        return int(time.monotonic() * 1000)

    def _on_destroy(self, _event=None) -> None:
        self._alive = False
        self._cancel_timers()
