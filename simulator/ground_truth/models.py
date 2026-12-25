"""Ground-truth simulator schemas and paired random draw helpers.

Hidden traits (true_cause, willingness, route health) are strictly separated
from merchant-observable order/payment records so policies and investigators
never leak ground-truth labels.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class InjectedIncident:
    incident_id: str
    segment: dict[str, str | None]  # e.g. {"method": "upi", "vpa_handle": "oksbi"}
    true_cause: str  # bank_degradation | upi_flow_degradation | merchant_integration_error | customer_side_spike
    start_time: datetime
    end_time: datetime
    degraded_failure_rate: float
    provider_downtime_emitted: bool
    provider_downtime_delay_minutes: int = 2
    misleading_error_code: bool = False


@dataclass(frozen=True)
class HiddenOrderTraits:
    true_cause: str
    initial_willingness: float
    willingness_half_life_hours: float
    p_organic: float
    p_alternative_acceptance: float
    p_complete_flow: float
    organic_paid: bool
    organic_pay_time: datetime | None


@dataclass(frozen=True)
class ObservableAttempt:
    attempt_id: str
    order_id: str
    timestamp: datetime
    status: str  # FAILED | CAPTURED | CANCELLED
    method: str
    vpa_handle: str | None
    bank: str | None
    error_code: str | None
    error_reason: str | None
    error_source: str | None
    error_step: str | None


@dataclass
class SimulatedOrder:
    order_id: str
    amount: int
    currency: str
    created_at: datetime
    consent: bool
    opted_out: bool
    is_ambiguous: bool
    is_fraud: bool
    initial_attempt: ObservableAttempt
    hidden: HiddenOrderTraits
    provider_downtime_active_at_failure: bool = False
    extra_events: list[ObservableAttempt] = field(default_factory=list)


def paired_rng(seed: int, *keys: object) -> random.Random:
    """Create a deterministic PRNG keyed by (seed, *keys) for paired policy comparison."""
    raw = "|".join([str(seed), *(str(k) for k in keys)]).encode("utf-8")
    digest = hashlib.sha256(raw).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))
