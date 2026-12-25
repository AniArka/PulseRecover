"""Evaluation metrics and paired confidence interval helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class PolicyRunResult:
    policy_name: str
    seed: int
    total_failed_orders: int
    eligible_orders: int
    recovered_orders: int
    recovered_paise: int
    messages_sent: int
    wasted_nudges: int
    unsafe_actions: int
    duplicate_actions: int
    total_actions: int

    @property
    def recovered_inr(self) -> float:
        return self.recovered_paise / 100.0

    @property
    def recovery_rate(self) -> float:
        return self.recovered_orders / self.eligible_orders if self.eligible_orders else 0.0

    @property
    def recovered_inr_per_eligible(self) -> float:
        return self.recovered_inr / self.eligible_orders if self.eligible_orders else 0.0

    @property
    def messages_per_recovered_order(self) -> float:
        return self.messages_sent / self.recovered_orders if self.recovered_orders else 0.0

    @property
    def duplicate_action_rate(self) -> float:
        return self.duplicate_actions / self.total_actions if self.total_actions else 0.0


def summarize_paired_diff(values: list[float]) -> dict[str, float]:
    """Compute mean, std, and 95% normal-approx confidence interval across seeds."""
    n = len(values)
    if n == 0:
        return {"n": 0, "mean": 0.0, "ci95_low": 0.0, "ci95_high": 0.0}
    mean = sum(values) / n
    if n == 1:
        return {"n": 1, "mean": mean, "ci95_low": mean, "ci95_high": mean}
    var = sum((x - mean) ** 2 for x in values) / (n - 1)
    se = math.sqrt(var / n)
    margin = 1.96 * se
    return {
        "n": n,
        "mean": mean,
        "ci95_low": mean - margin,
        "ci95_high": mean + margin,
    }
