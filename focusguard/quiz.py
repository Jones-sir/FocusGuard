# -*- coding: utf-8 -*-
"""One-digit × two-digit multiplication quiz logic (pure, testable)."""
from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Question:
    a: int
    b: int

    @property
    def answer(self) -> int:
        return self.a * self.b

    @property
    def text(self) -> str:
        return f"{self.a} × {self.b} = ?"


class QuizEngine:
    """Generates a question whose factors are a one-digit and a two-digit number."""

    def __init__(self, rng: Optional[random.Random] = None):
        self._rng = rng or random.Random()
        self._last: Optional[Question] = None

    def new_question(self) -> Question:
        for _ in range(20):
            a = self._rng.randint(2, 9)
            b = self._rng.choice([n for n in range(11, 100) if n % 10 != 0])
            q = Question(a, b)
            if q != self._last:
                self._last = q
                return q
        # Practically unreachable; guarantees a return value regardless.
        self._last = Question(7, 43)
        return self._last

    @staticmethod
    def check(question: Question, raw: str) -> bool:
        s = (raw or "").strip()
        if not s or len(s) > 4 or not all("0" <= ch <= "9" for ch in s):
            return False
        return int(s) == question.answer

    @staticmethod
    def hint(question: Question) -> str:
        tens = (question.b // 10) * 10
        ones = question.b % 10
        return (
            f"提示：把 {question.b} 拆成 {tens} + {ones}，"
            f"先算 {question.a}×{tens}，再算 {question.a}×{ones}，最后相加。"
        )


def sanitize_input(proposed: str) -> bool:
    """Tk validatecommand: allow empty or 1-4 ASCII digits only."""
    return proposed == "" or (len(proposed) <= 4 and all("0" <= ch <= "9" for ch in proposed))
