"""Normalize Razorpay webhook and simulator payloads into a unified payment event."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


EVENT_STATUS_MAP = {
    "payment.created": "CREATED",
    "payment.pending": "PENDING",
    "payment.failed": "FAILED",
    "payment.authorized": "AUTHORIZED",
    "payment.captured": "CAPTURED",
    "payment.cancelled": "CANCELLED",
    "order.paid": "CAPTURED",
    "payment_link.paid": "CAPTURED",
}


@dataclass(frozen=True)
class NormalizedPaymentEvent:
    provider_payment_id: str
    provider_order_id: str | None
    reference_id: str | None
    payment_link_id: str | None
    amount: int
    currency: str
    target_status: str
    method: str | None
    segment_fields: dict[str, Any]
    error_code: str | None
    error_reason: str | None
    provider_updated_at: int
    source: str
    event_type: str


def _extract_vpa_handle(vpa: Any) -> str | None:
    if isinstance(vpa, str) and "@" in vpa:
        handle = vpa.split("@", 1)[1].strip().lower()
        return handle or None
    return None


def normalize_payment_event(
    *,
    source: str,
    event_type: str,
    payload: dict[str, Any],
) -> NormalizedPaymentEvent | None:
    """Extract a normalized payment event from Razorpay or simulator payloads.

    Returns None for non-payment events (e.g., downtime signals).
    Builds segment_fields strictly from fields present in the payload.
    """
    target_status = EVENT_STATUS_MAP.get(event_type)
    if target_status is None:
        return None

    if source == "simulator":
        entity = payload.get("payment", payload)
        order_entity = payload.get("order", {})
        plink_entity = payload.get("payment_link", {})
    else:
        inner = payload.get("payload", payload)
        entity = inner.get("payment", {}).get("entity", {})
        order_entity = inner.get("order", {}).get("entity", {})
        plink_entity = inner.get("payment_link", {}).get("entity", {})
        if not entity and event_type == "payment_link.paid":
            payments = plink_entity.get("payments") or []
            if payments:
                entity = payments[0]
            order_entity = {"id": plink_entity.get("order_id"), "receipt": plink_entity.get("reference_id")}

    provider_payment_id = entity.get("id") or entity.get("payment_id")
    if not provider_payment_id:
        return None

    provider_order_id = entity.get("order_id") or order_entity.get("id") or plink_entity.get("order_id")
    reference_id = (
        entity.get("reference_id")
        or order_entity.get("receipt")
        or plink_entity.get("reference_id")
    )
    payment_link_id = entity.get("payment_link_id") or plink_entity.get("id")
    if not payment_link_id:
        desc = entity.get("description")
        if isinstance(desc, str):
            m = re.match(r"^#([A-Za-z0-9_]+)$", desc.strip())
            if m:
                payment_link_id = f"plink_{m.group(1)}"

    segment_fields: dict[str, Any] = {}
    method = entity.get("method")
    if method:
        segment_fields["method"] = method
    if entity.get("bank"):
        segment_fields["bank"] = entity["bank"]
    vpa_handle = entity.get("vpa_handle") or _extract_vpa_handle(entity.get("vpa"))
    if vpa_handle:
        segment_fields["vpa_handle"] = vpa_handle
    if entity.get("wallet"):
        segment_fields["wallet"] = entity["wallet"]
    if entity.get("error_source"):
        segment_fields["error_source"] = entity["error_source"]
    if entity.get("error_step"):
        segment_fields["error_step"] = entity["error_step"]

    provider_ts = int(
        entity.get("updated_at")
        or entity.get("created_at")
        or payload.get("created_at")
        or 0
    )

    return NormalizedPaymentEvent(
        provider_payment_id=provider_payment_id,
        provider_order_id=provider_order_id,
        reference_id=reference_id,
        payment_link_id=payment_link_id,
        amount=int(entity.get("amount") or order_entity.get("amount") or plink_entity.get("amount") or 0),
        currency=str(entity.get("currency") or order_entity.get("currency") or "INR"),
        target_status=target_status,
        method=method,
        segment_fields=segment_fields,
        error_code=entity.get("error_code"),
        error_reason=entity.get("error_reason"),
        provider_updated_at=provider_ts,
        source=source,
        event_type=event_type,
    )
