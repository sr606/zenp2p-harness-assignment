"""Per-invoice budget tracker: steps, tokens, cost, wall time."""
from __future__ import annotations

import time


MAX_STEPS = 12
MAX_TOKENS = 30_000
MAX_COST_INR = 5.0
MAX_TIME_SECONDS = 90.0


class BudgetExceeded(Exception):
    def __init__(self, what: str):
        self.what = what
        super().__init__(f"Budget exceeded: {what}")


class Budget:
    def __init__(self):
        self.steps = 0
        self.tokens = 0
        self.cost_inr = 0.0
        self.start_time = time.time()

    def add_step(self):
        self.steps += 1
        if self.steps > MAX_STEPS:
            raise BudgetExceeded(f"steps ({self.steps} > {MAX_STEPS})")

    def add_tokens(self, count: int):
        self.tokens += count
        if self.tokens > MAX_TOKENS:
            raise BudgetExceeded(f"tokens ({self.tokens} > {MAX_TOKENS})")

    def add_cost(self, inr: float):
        self.cost_inr += inr
        if self.cost_inr > MAX_COST_INR:
            raise BudgetExceeded(f"cost (Rs {self.cost_inr:.2f} > {MAX_COST_INR})")

    def check_time(self):
        elapsed = time.time() - self.start_time
        if elapsed > MAX_TIME_SECONDS:
            raise BudgetExceeded(f"time ({elapsed:.0f}s > {MAX_TIME_SECONDS}s)")

    @property
    def elapsed(self) -> float:
        return time.time() - self.start_time
