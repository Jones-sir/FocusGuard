# -*- coding: utf-8 -*-
"""GUI-logic tests for AnimatedPrompt (canvas stays in withdrawn Tk root)."""
import sys
import time
import tkinter as tk
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "vendor"))

from focusguard.prompt_anim import (  # noqa: E402
    ACCENT_LIGHT,
    HIGHLIGHT_FG,
    AnimatedPrompt,
)

TEXT = "你点进来是为了做什么？"


class AnimatedPromptTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass

    def pump(self, ms):
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.008)

    def make(self, mode, speed="fast", size=11):
        done = []
        widget = AnimatedPrompt(
            self.root, TEXT, mode=mode, speed=speed, font_size=size,
            on_done=lambda: done.append(1),
        )
        widget.pack()
        return widget, done

    def colors(self, w):
        return [w.itemcget(item, "fill") for item in w._char_items]

    def test_off_mode_is_static(self):
        w, done = self.make("off")
        w.play()
        self.pump(80)
        self.assertEqual(done, [1])
        self.assertEqual(len(w._char_items), len(TEXT))
        self.assertTrue(all(c == ACCENT_LIGHT for c in self.colors(w)))
        self.assertEqual(w.itemcget(w._bar_item, "state"), "hidden")

    def test_full_mode_pop_then_highlight(self):
        w, done = self.make("full")
        w.play()
        # Just after starting, not every character should be visible yet.
        self.pump(70)
        states = [w.itemcget(item, "state") for item in w._char_items]
        self.assertIn("hidden", states)
        self.assertEqual(done, [])
        self.pump(2200)
        self.assertEqual(done, [1])
        self.assertEqual(self.colors(w), [HIGHLIGHT_FG] * len(TEXT))
        self.assertEqual(w.itemcget(w._bar_item, "state"), "normal")
        # Bar ends up spanning the whole text.
        x0, _y0, x1, _y1 = w.coords(w._bar_item)
        self.assertGreaterEqual(x1 - x0, w._total_w)

    def test_sweep_mode_highlights_without_pop(self):
        w, done = self.make("sweep")
        w.play()
        self.pump(40)
        # All characters are visible up front (dim), sweep is in progress.
        states = [w.itemcget(item, "state") for item in w._char_items]
        self.assertNotIn("hidden", states)
        self.pump(1600)
        self.assertEqual(done, [1])
        self.assertEqual(self.colors(w), [HIGHLIGHT_FG] * len(TEXT))

    def test_pop_only_ends_accent_light(self):
        w, done = self.make("pop")
        w.play()
        self.pump(1300)
        self.assertEqual(done, [1])
        self.assertEqual(self.colors(w), [ACCENT_LIGHT] * len(TEXT))
        self.assertEqual(w.itemcget(w._bar_item, "state"), "hidden")

    def test_replay_and_destroy_are_safe(self):
        w, done = self.make("full")
        w.play()
        self.pump(60)
        w.play()          # restart mid-way should not raise or double-fire
        self.pump(60)
        w.destroy()
        self.pump(60)
        self.assertLessEqual(len(done), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
