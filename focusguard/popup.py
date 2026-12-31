# -*- coding: utf-8 -*-
"""The unavoidable focus quiz popup (tkinter, no title bar, no close button)."""
from __future__ import annotations

import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, List, Optional

from . import winapi
from .prompt_anim import AnimatedPrompt
from .quiz import QuizEngine, Question, sanitize_input

# Palette (dark, calm, high-contrast)
BG = "#0B1220"
CARD = "#101C2F"
INPUT_BG = "#0A1424"
TEXT = "#F8FAFC"
MUTED = "#94A3B8"
DIM = "#64748B"
BORDER = "#334155"
ACCENT = "#22C55E"
ACCENT_LIGHT = "#4ADE80"
ACCENT_DARK = "#16A34A"
DANGER = "#F87171"
GREEN_TEXT = "#4ADE80"


class QuizPopup:
    BASE_W = 640
    BASE_H = 488

    def __init__(
        self,
        root: tk.Tk,
        engine: QuizEngine,
        on_solved: Callable[[], None],
        suspend_event,
        on_dismiss: Optional[Callable[[], None]] = None,
    ):
        self.root = root
        self.engine = engine
        self.on_solved = on_solved
        self.on_dismiss = on_dismiss
        self.suspend_event = suspend_event
        self.win: Optional[tk.Toplevel] = None
        self.entry: Optional[tk.Entry] = None
        self.submit_btn: Optional[tk.Button] = None
        self.dismiss_btn: Optional[tk.Button] = None
        self.feedback_label: Optional[tk.Label] = None
        self.var = tk.StringVar(master=root, value="")
        self.question: Optional[Question] = None
        self.solved = False
        self.test_mode = False
        self.context = "channels"
        self._solved_text = "答对了。关掉提醒，去做你真正想做的事吧。"
        self.wrong_count = 0
        self._after_ids: List[str] = []
        self._focus_job: Optional[str] = None
        self._scale = 1.0
        self._fonts: dict = {}
        self._hwnd: int = 0
        self._prompt_anim: Optional[AnimatedPrompt] = None

    # -- helpers -----------------------------------------------------------
    @property
    def is_active(self) -> bool:
        return self.win is not None

    def _px(self, value: float) -> int:
        return max(1, int(round(value * self._scale)))

    def _font(self, name: str, size: int, weight: str = "normal"):
        key = (name, size, weight)
        if key not in self._fonts:
            self._fonts[key] = tkfont.Font(self.root, family=name, size=size, weight=weight)
        return self._fonts[key]

    def _after(self, ms: int, callback: Callable[[], None]) -> str:
        def guarded():
            if self.win is not None:
                callback()

        aid = self.root.after(ms, guarded)
        self._after_ids.append(aid)
        return aid

    def _cancel_timers(self) -> None:
        for aid in self._after_ids:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        self._after_ids.clear()
        self._focus_job = None

    def _teardown(self) -> None:
        self._cancel_timers()
        if self._prompt_anim is not None:
            try:
                self._prompt_anim.cancel()
            except Exception:
                pass
            self._prompt_anim = None
        win = self.win
        self.win = None
        self.entry = None
        self.submit_btn = None
        self.dismiss_btn = None
        self.feedback_label = None
        if win is not None:
            try:
                win.grab_release()
            except Exception:
                pass
            try:
                win.destroy()
            except Exception:
                pass

    # -- public API --------------------------------------------------------
    def show(
        self,
        today_count: int,
        test: bool = False,
        *,
        context: str = "channels",
        title: Optional[str] = None,
        subtitle: Optional[str] = None,
        eyebrow: Optional[str] = None,
        footer: Optional[str] = None,
        button_text: Optional[str] = None,
        solved_text: Optional[str] = None,
        prompt_text: Optional[str] = None,
        prompt_mode: str = "full",
        prompt_speed: str = "normal",
        dismiss_text: Optional[str] = None,
    ) -> None:
        if self.win is not None:
            return
        self.test_mode = test
        self.context = "test" if test else context
        self._solved_text = solved_text or "答对了。关掉提醒，去做你真正想做的事吧。"
        self.solved = False
        self.wrong_count = 0
        self.var.set("")
        self.question = self.engine.new_question()
        self._scale = self._compute_scale()

        s = self._scale
        w = self._px(self.BASE_W)
        h = self._px(self.BASE_H + (64 if prompt_text else 0))
        win = tk.Toplevel(self.root)
        self.win = win
        win.withdraw()
        win.overrideredirect(True)          # no native close/minimize buttons
        win.title("FocusGuardQuiz")
        win.configure(bg=BG)
        win.resizable(False, False)
        try:
            win.attributes("-topmost", True)
        except tk.TclError:
            pass
        # WM_CLOSE (Alt+F4, taskkill graceful, etc.) is refused while unsolved.
        win.protocol("WM_DELETE_WINDOW", self._ignore_close)
        win.bind("<Alt-F4>", self._ignore_close)
        win.bind("<Escape>", self._ignore_close)
        win.bind("<Return>", self._submit)
        win.bind("<KP_Enter>", self._submit)

        # Accent strip at the top
        tk.Frame(win, bg=ACCENT, height=self._px(5)).pack(fill="x")

        body = tk.Frame(win, bg=BG)
        body.pack(fill="both", expand=True)

        final_footer = footer or (
            "这是测试弹窗，不计入今日拦截  ·  退出守护请在系统托盘右键"
            if test else
            f"今日已拦截 {today_count} 次  ·  退出守护请在系统托盘右键"
        )
        footer_label = tk.Label(
            body, text=final_footer,
            bg=BG, fg=DIM, font=self._font("Microsoft YaHei UI", 8), anchor="w",
        )
        footer_label.pack(side="bottom", fill="x", padx=self._px(36), pady=(0, self._px(18)))

        inner = tk.Frame(body, bg=BG)
        inner.pack(fill="both", expand=True, padx=self._px(36), pady=(self._px(24), 0))

        # Eyebrow row: left = status, right = dismiss (×) which closes the
        # window that triggered this quiz without answering.
        row = tk.Frame(inner, bg=BG)
        row.pack(fill="x")
        tk.Label(
            row, text=(eyebrow or ("● 专注守卫 · 测试模式" if test else "● 专注守卫")),
            bg=BG, fg=ACCENT, font=self._font("Microsoft YaHei UI", 9, "bold"),
        ).pack(side="left")

        dismiss = tk.Button(
            row, text="✕", command=self._dismiss,
            font=self._font("Segoe UI", 12, "bold"),
            bg=BG, fg=MUTED, activebackground="#1E293B",
            activeforeground=DANGER, relief="flat", bd=0, cursor="hand2",
            highlightthickness=0, takefocus=0, padx=self._px(6), pady=0,
        )
        self.dismiss_btn = dismiss
        dismiss.pack(side="right")
        dismiss.bind("<Enter>", lambda _e: self._hover_dismiss(True))
        dismiss.bind("<Leave>", lambda _e: self._hover_dismiss(False))
        if dismiss_text:
            tk.Label(
                row, text=dismiss_text, bg=BG, fg=DIM,
                font=self._font("Microsoft YaHei UI", 8),
            ).pack(side="right", padx=(0, self._px(6)))

        # Heading
        title_text = title or ("专注答题提醒 · 测试" if test else "视频号，已替你关掉")
        tk.Label(
            inner, text=title_text, bg=BG, fg=TEXT,
            font=self._font("Microsoft YaHei UI", 21, "bold"), anchor="w",
        ).pack(fill="x", pady=(self._px(10), self._px(5)))

        default_subtitle = (
            "这是一个测试弹窗，用来检查答题窗口是否正常。真正拦截视频号时，也会出现这道题。"
            if test else
            "刚才的页面已经关闭。先算对下面这道题，再决定要不要继续。"
        )
        subtitle = subtitle or default_subtitle
        tk.Label(
            inner, text=subtitle, bg=BG, fg=MUTED,
            font=self._font("Microsoft YaHei UI", 10), anchor="w", justify="left",
            wraplength=self._px(self.BASE_W - 76),
        ).pack(fill="x", pady=(0, self._px(15)))

        if prompt_text:
            anim = AnimatedPrompt(
                inner, prompt_text, mode=prompt_mode, speed=prompt_speed, bg=BG,
            )
            self._prompt_anim = anim
            anim.pack(anchor="w", pady=(0, self._px(10)))

        # Equation card
        card = tk.Frame(inner, bg=CARD, highlightbackground="#1E293B",
                        highlightthickness=self._px(1))
        card.pack(fill="x")
        eq = tk.Frame(card, bg=CARD)
        eq.pack(pady=self._px(12))
        q = self.question
        tk.Label(eq, text=f"{q.a} × {q.b}", bg=CARD, fg=TEXT,
                 font=self._font("Segoe UI", 34, "bold")).pack(side="left")
        tk.Label(eq, text=" = ", bg=CARD, fg=MUTED,
                 font=self._font("Segoe UI", 30, "bold")).pack(side="left", padx=(self._px(4), 0))
        tk.Label(eq, text="?", bg=CARD, fg=ACCENT,
                 font=self._font("Segoe UI", 34, "bold")).pack(side="left")

        # Input + submit
        vcmd = (self.root.register(sanitize_input), "%P")
        entry = tk.Entry(
            inner, textvariable=self.var, width=7, justify="center",
            font=self._font("Segoe UI", 27, "bold"), bg=INPUT_BG, fg=TEXT,
            insertbackground=ACCENT, relief="flat", bd=0,
            highlightthickness=self._px(2), highlightbackground=BORDER,
            highlightcolor=ACCENT, validate="key", validatecommand=vcmd,
        )
        self.entry = entry
        entry.pack(pady=(self._px(13), self._px(10)), ipady=self._px(3))
        entry.bind("<KeyRelease>", self._on_key_release)

        btn = tk.Button(
            inner, text=(button_text or "交卷 · 回去做正事"), command=self._submit,
            font=self._font("Microsoft YaHei UI", 12, "bold"),
            bg=ACCENT, fg="#052E16", activebackground=ACCENT_LIGHT,
            activeforeground="#052E16", relief="flat", bd=0, cursor="hand2",
            highlightthickness=0, takefocus=0,
        )
        self.submit_btn = btn
        btn.pack(fill="x", ipady=self._px(7))
        btn.bind("<Enter>", lambda _e: self._hover(True))
        btn.bind("<Leave>", lambda _e: self._hover(False))

        fb = tk.Label(
            inner, text="", bg=BG, fg=DANGER,
            font=self._font("Microsoft YaHei UI", 10), anchor="w", justify="left",
            wraplength=self._px(self.BASE_W - 76), height=2,
        )
        self.feedback_label = fb
        fb.pack(fill="x", pady=(self._px(8), 0))

        # Geometry: centre on the primary screen.
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - self._px(8))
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
        self._bring_to_front()
        self._after(110, self._bring_to_front)
        self._focus_job = self._after(350, self._enforce_focus)
        if self._prompt_anim is not None:
            self.root.after(180, self._play_prompt_anim)

    def _play_prompt_anim(self) -> None:
        if self._prompt_anim is not None and self.win is not None:
            self._prompt_anim.play()

    def close_force(self) -> None:
        """Used only when the user confirms exiting from the tray menu."""
        self.solved = True
        self._teardown()

    # -- focus / close guards ---------------------------------------------
    def _bring_to_front(self) -> None:
        win = self.win
        if win is None:
            return
        try:
            win.attributes("-topmost", True)
            win.lift()
            if self._hwnd and not winapi.force_foreground(self._hwnd):
                # Fall back to Tk's own activation if the Win32 nudge missed.
                win.focus_force()
            win.focus_force()
            if self.entry is not None and not self.solved:
                self.entry.focus_set()
        except tk.TclError:
            pass

    def _enforce_focus(self) -> None:
        self._focus_job = None
        if self.win is None or self.solved:
            return
        if not self.suspend_event.is_set():
            try:
                self.win.attributes("-topmost", True)
                in_front = (self._hwnd and winapi.get_foreground_window() == self._hwnd) or \
                    (self.root.focus_displayof() is not None and
                     str(self.root.focus_displayof()).startswith(str(self.win)))
                if not in_front:
                    self.win.lift()
                    self._bring_to_front()
            except tk.TclError:
                return
        self._focus_job = self._after(350, self._enforce_focus)

    def _ignore_close(self, _event=None):
        # Swallow Alt+F4 / Escape; no title-bar X exists on this window.
        return "break"

    # -- interactions ------------------------------------------------------
    def _hover(self, entering: bool) -> None:
        if self.submit_btn is None or self.solved:
            return
        try:
            self.submit_btn.configure(bg=ACCENT_LIGHT if entering else ACCENT)
        except tk.TclError:
            pass

    def _hover_dismiss(self, entering: bool) -> None:
        if self.dismiss_btn is None or self.win is None:
            return
        try:
            self.dismiss_btn.configure(
                fg=DANGER if entering else MUTED,
                bg="#1E293B" if entering else BG,
            )
        except tk.TclError:
            pass

    def _dismiss(self, _event=None):
        """The × : skip the quiz and close the window that triggered it."""
        if self.win is None or self.solved:
            return "break"
        self.solved = True
        self._teardown()
        try:
            if self.on_dismiss is not None:
                self.on_dismiss()
        except Exception:
            pass
        return "break"

    def _on_key_release(self, _event=None) -> None:
        if self.entry is None or self.solved:
            return
        try:
            self.entry.configure(highlightcolor=ACCENT, highlightbackground=BORDER)
        except tk.TclError:
            pass

    def _feedback(self, text: str, color: str) -> None:
        if self.feedback_label is not None:
            try:
                self.feedback_label.configure(text=text, fg=color)
            except tk.TclError:
                pass

    def _submit(self, _event=None):
        if self.win is None or self.solved or self.question is None:
            return "break"
        raw = self.var.get().strip()
        if not raw:
            self._feedback("先输入答案，再交卷。", DANGER)
            self._bring_to_front()
            return "break"
        if self.engine.check(self.question, raw):
            self.solved = True
            self._feedback(self._solved_text, GREEN_TEXT)
            if self.entry is not None:
                self.entry.configure(state="disabled", disabledbackground=INPUT_BG,
                                     disabledforeground=GREEN_TEXT,
                                     highlightbackground=ACCENT, highlightcolor=ACCENT)
            if self.submit_btn is not None:
                self.submit_btn.configure(text="✓ 答对了", state="disabled",
                                          disabledforeground="#052E16", bg=ACCENT_DARK)
            self._after(700, self._finish_solved)
            return "break"

        # Wrong answer: never closes; after 2 mistakes offer a decomposition hint.
        self.wrong_count += 1
        try:
            self.root.bell()
        except tk.TclError:
            pass
        if self.wrong_count == 1:
            msg = "算错了，再检查一下。题目不变。"
        else:
            msg = "算错了。" + self.engine.hint(self.question)
        self._feedback(msg, DANGER)
        if self.entry is not None:
            try:
                self.entry.configure(highlightcolor=DANGER, highlightbackground=DANGER)
            except tk.TclError:
                pass
        self.var.set("")
        self._bring_to_front()
        return "break"

    def _finish_solved(self) -> None:
        if self.win is None:
            return
        self._teardown()
        try:
            self.on_solved()
        except Exception:
            pass

    # -- DPI ---------------------------------------------------------------
    def _compute_scale(self) -> float:
        try:
            scale = float(self.root.winfo_fpixels("1i")) / 96.0
        except Exception:
            scale = 1.0
        return max(1.0, min(2.5, round(scale, 2)))
