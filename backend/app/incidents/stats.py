"""Statistical helpers for incident detection: one-sided binomial test and BH FDR."""

from __future__ import annotations

import math


def one_sided_binomial_p_value(k: int, n: int, p0: float) -> float:
    """Compute exact P(X >= k | X ~ Binomial(n, p0)) in log-space for stability."""
    if n <= 0 or k <= 0:
        return 1.0
    if k > n:
        return 0.0
    if p0 <= 0.0:
        return 0.0 if k > 0 else 1.0
    if p0 >= 1.0:
        return 1.0

    log_p = math.log(p0)
    log_q = math.log(1.0 - p0)
    log_n_fact = math.lgamma(n + 1)

    total = 0.0
    for i in range(k, n + 1):
        log_pmf = (
            log_n_fact
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        total += math.exp(log_pmf)
    return min(1.0, total)


def benjamini_hochberg(p_values: list[float], alpha: float) -> list[bool]:
    """Return boolean list indicating which hypotheses pass BH FDR control at ``alpha``."""
    m = len(p_values)
    if m == 0:
        return []

    indexed = sorted(enumerate(p_values), key=lambda item: item[1])
    max_passing_rank = -1
    for rank, (_, p_val) in enumerate(indexed, start=1):
        threshold = (rank / m) * alpha
        if p_val <= threshold:
            max_passing_rank = rank

    rejected = [False] * m
    if max_passing_rank > 0:
        for rank, (orig_idx, _) in enumerate(indexed, start=1):
            if rank <= max_passing_rank:
                rejected[orig_idx] = True
    return rejected
