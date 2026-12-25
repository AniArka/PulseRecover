"""Normalize Razorpay and simulator downtime signals into one incident-signal model."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True)
class NormalizedDowntimeSignal:
    downtime_id: str
    source: str  # razorpay | simulator
    method: str
    vpa_handle: str | None
    bank: str | None
    issuer: str | None
    started_at: datetime
    resolved_at: datetime | None
    severity: str

    @property
    def segment_key(self) -> tuple[str, str | None, str | None]:
        return (self.method, self.vpa_handle, self.bank)


def normalize_razorpay_downtime(item: dict[str, Any]) -> NormalizedDowntimeSignal:
    """Normalize a single item from Razorpay GET /v1/payments/downtimes."""
    inst = item.get("instrument") or {}
    begin = item.get("begin")
    end = item.get("end")
    started_at = (
        datetime.fromtimestamp(int(begin), tz=timezone.utc)
        if begin is not None
        else datetime.now(timezone.utc)
    )
    resolved_at = (
        datetime.fromtimestamp(int(end), tz=timezone.utc)
        if end is not None
        else None
    )
    return NormalizedDowntimeSignal(
        downtime_id=str(item["id"]),
        source="razorpay",
        method=str(item.get("method", "unknown")),
        vpa_handle=inst.get("vpa_handle"),
        bank=inst.get("bank"),
        issuer=inst.get("issuer"),
        started_at=started_at,
        resolved_at=resolved_at,
        severity=str(item.get("severity", "high")),
    )
