"""Payment and order state machine and reconciler.

Enforces monotonic state transitions so older failure events never regress
later authoritative success states, and marks ambiguous states for
reconciliation rather than allowing unsafe customer-facing actions.
"""

from __future__ import annotations

from datetime import datetime, timezone
import re
import uuid
from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Action, AuditLog, Order, Payment
from backend.app.payments.normalizer import NormalizedPaymentEvent

# Precedence rank for payment statuses. Higher rank wins on out-of-order delivery.
STATUS_RANK = {
    "CREATED": 1,
    "PENDING": 2,
    "FAILED": 2,
    "AUTHORIZED": 3,
    "CAPTURED": 4,
    "CANCELLED": 4,
}


class ProviderStateFetcher(Protocol):
    def fetch_payment_status(self, provider_payment_id: str) -> str | None: ...


@dataclass(frozen=True)
class ReconcileResult:
    order_id: str
    payment_id: str
    order_status: str
    payment_status: str
    recovery_status: str
    regressed_blocked: bool = False
    ambiguous: bool = False


def _add_audit(
    db: Session,
    *,
    object_type: str,
    object_id: str,
    decision: str,
    reason: str,
    details: dict | None = None,
) -> None:
    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            actor="reconciler",
            object_type=object_type,
            object_id=object_id,
            decision=decision,
            reason=reason,
            details_json=details,
        )
    )


def _find_or_create_order(
    db: Session,
    evt: NormalizedPaymentEvent,
    existing_payment: Payment | None = None,
) -> Order:
    order = None
    if existing_payment is not None:
        order = db.get(Order, existing_payment.order_id)
    if order is None and evt.provider_order_id:
        order = db.scalar(select(Order).where(Order.provider_order_id == evt.provider_order_id))
    if order is None and evt.reference_id:
        order = db.scalar(select(Order).where(Order.reference_id == evt.reference_id))
    if order is None and evt.reference_id:
        order = db.get(Order, evt.reference_id)
    # Map recovery Payment Link ID or `<order_id>_s<step>` reference back through actions table
    if order is None and evt.payment_link_id:
        action = db.scalar(select(Action).where(Action.link_id == evt.payment_link_id))
        if action is not None:
            order = db.get(Order, action.order_id)
    if order is None and evt.reference_id:
        m = re.match(r"^(ord_[a-f0-9]+)_s\d+$", evt.reference_id)
        if m:
            order = db.get(Order, m.group(1))
        else:
            action = db.scalar(
                select(Action).where(Action.idempotency_key == evt.reference_id.replace("_s", ":step_"))
            )
            if action is not None:
                order = db.get(Order, action.order_id)

    if order is not None:
        if evt.provider_order_id and not order.provider_order_id:
            order.provider_order_id = evt.provider_order_id
        return order

    created_at = (
        datetime.fromtimestamp(int(evt.provider_updated_at), tz=timezone.utc)
        if evt.provider_updated_at and evt.provider_updated_at > 0
        else datetime.now(timezone.utc)
    )
    order = Order(
        id=f"ord_{uuid.uuid4().hex[:16]}",
        provider_order_id=evt.provider_order_id,
        reference_id=evt.reference_id,
        amount=evt.amount,
        currency=evt.currency,
        status="unpaid",
        recovery_status="eligible",
        created_at=created_at,
    )
    db.add(order)
    db.flush()
    return order


def apply_payment_event(
    db: Session,
    evt: NormalizedPaymentEvent,
    provider_fetcher: ProviderStateFetcher | None = None,
) -> ReconcileResult:
    """Apply a normalized payment event to Order and Payment state idempotently."""
    payment = db.scalar(
        select(Payment).where(Payment.provider_payment_id == evt.provider_payment_id)
    )
    order = _find_or_create_order(db, evt, existing_payment=payment)

    if payment is None:
        payment = Payment(
            id=f"pay_{uuid.uuid4().hex[:16]}",
            order_id=order.id,
            provider_payment_id=evt.provider_payment_id,
            status=evt.target_status,
            method=evt.method,
            segment_fields_json=evt.segment_fields,
            error_code=evt.error_code,
            error_reason=evt.error_reason,
            provider_updated_at=evt.provider_updated_at,
        )
        db.add(payment)
        db.flush()
        _sync_order_from_payment(db, order, payment, evt)
        db.commit()
        return ReconcileResult(
            order_id=order.id,
            payment_id=payment.id,
            order_status=order.status,
            payment_status=payment.status,
            recovery_status=order.recovery_status,
        )

    current_status = payment.status
    current_rank = STATUS_RANK.get(current_status, 0)
    target_rank = STATUS_RANK.get(evt.target_status, 0)
    prev_ts = payment.provider_updated_at or 0

    # Block older/lower-precedence failure or pending events from regressing success.
    if current_status == "CAPTURED" and evt.target_status != "CAPTURED":
        _add_audit(
            db,
            object_type="payment",
            object_id=payment.id,
            decision="block_regression",
            reason=f"Ignored {evt.target_status} ({evt.event_type}) because payment is already CAPTURED",
            details={"event_ts": evt.provider_updated_at, "prev_ts": prev_ts},
        )
        _sync_order_from_payment(db, order, payment, evt)
        db.commit()
        return ReconcileResult(
            order_id=order.id,
            payment_id=payment.id,
            order_status=order.status,
            payment_status=payment.status,
            recovery_status=order.recovery_status,
            regressed_blocked=True,
        )

    if target_rank < current_rank and evt.provider_updated_at <= prev_ts:
        _add_audit(
            db,
            object_type="payment",
            object_id=payment.id,
            decision="block_stale_event",
            reason=f"Ignored stale {evt.target_status} older than {current_status}",
            details={"event_ts": evt.provider_updated_at, "prev_ts": prev_ts},
        )
        db.commit()
        return ReconcileResult(
            order_id=order.id,
            payment_id=payment.id,
            order_status=order.status,
            payment_status=payment.status,
            recovery_status=order.recovery_status,
            regressed_blocked=True,
        )

    # Conflicting terminal states (e.g., AUTHORIZED -> FAILED with newer ts, or CANCELLED vs CAPTURED)
    if current_status == "CANCELLED" and evt.target_status == "CAPTURED":
        resolved = provider_fetcher.fetch_payment_status(payment.provider_payment_id) if provider_fetcher else None
        if resolved is None:
            payment.status = "NEEDS_RECONCILIATION"
            order.status = "ambiguous"
            order.recovery_status = "paused"
            _add_audit(
                db,
                object_type="order",
                object_id=order.id,
                decision="mark_ambiguous",
                reason="Conflicting CANCELLED vs CAPTURED and provider state unavailable",
            )
            db.commit()
            return ReconcileResult(
                order_id=order.id,
                payment_id=payment.id,
                order_status=order.status,
                payment_status=payment.status,
                recovery_status=order.recovery_status,
                ambiguous=True,
            )
        evt_status = resolved
    else:
        evt_status = evt.target_status

    payment.status = evt_status
    if evt.method:
        payment.method = evt.method
    if evt.segment_fields:
        merged = dict(payment.segment_fields_json or {})
        merged.update(evt.segment_fields)
        payment.segment_fields_json = merged
    if evt_status == "FAILED":
        payment.error_code = evt.error_code
        payment.error_reason = evt.error_reason
    elif evt_status == "CAPTURED":
        payment.error_code = None
        payment.error_reason = None

    if evt.provider_updated_at >= prev_ts:
        payment.provider_updated_at = evt.provider_updated_at

    _sync_order_from_payment(db, order, payment, evt)
    db.commit()
    return ReconcileResult(
        order_id=order.id,
        payment_id=payment.id,
        order_status=order.status,
        payment_status=payment.status,
        recovery_status=order.recovery_status,
    )


def _sync_order_from_payment(
    db: Session,
    order: Order,
    payment: Payment,
    evt: NormalizedPaymentEvent,
) -> None:
    if order.status == "paid":
        # Paid order blocks all further recovery even if another attempt fails.
        order.recovery_status = "completed"
        if payment.status == "FAILED":
            _add_audit(
                db,
                object_type="order",
                object_id=order.id,
                decision="keep_paid",
                reason="Order already paid; subsequent/other failed attempt does not reopen recovery",
                details={"payment_id": payment.id},
            )
        return

    if payment.status == "CAPTURED":
        order.status = "paid"
        order.recovery_status = "completed"
        pending_actions = db.scalars(
            select(Action).where(
                Action.order_id == order.id,
                Action.status.in_(["pending", "pending_approval", "held"]),
            )
        ).all()
        for act in pending_actions:
            act.status = "blocked"
            act.decision_reason = "Order paid; pending recovery stopped"
        _add_audit(
            db,
            object_type="order",
            object_id=order.id,
            decision="order_paid",
            reason=f"Payment {payment.provider_payment_id} captured; recovery completed",
        )
    elif payment.status == "CANCELLED" and order.status != "ambiguous":
        order.status = "cancelled"
        order.recovery_status = "exhausted"
    elif payment.status == "NEEDS_RECONCILIATION":
        order.status = "ambiguous"
        order.recovery_status = "paused"
