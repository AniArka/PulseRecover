"""Idempotent recovery executor with pre-send re-checks, approvals, and kill switch."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.models import Action, AuditLog, Incident, Order, Payment
from backend.app.policies.engine import PolicyAction, PolicyDecision, PolicyInput, evaluate_policy
from backend.app.policies.policy_config import PolicyConfig
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import PaymentLinkAdapter, PaymentLinkResult


class KillSwitchState:
    """Global recovery kill switch backed by AuditLog state + in-process cache."""

    enabled: bool = False


def is_kill_switch_enabled(db: Session) -> bool:
    latest = db.scalar(
        select(AuditLog)
        .where(AuditLog.object_type == "system", AuditLog.object_id == "kill_switch")
        .order_by(AuditLog.time.desc())
        .limit(1)
    )
    if latest is not None:
        return latest.decision == "kill_switch_enabled"
    return False


def set_kill_switch(db: Session, enabled: bool, actor: str = "merchant_admin") -> None:
    KillSwitchState.enabled = enabled
    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            actor=actor,
            object_type="system",
            object_id="kill_switch",
            decision="kill_switch_enabled" if enabled else "kill_switch_disabled",
            reason="Global recovery kill switch updated by operator",
        )
    )
    db.commit()


def _log_audit(
    db: Session,
    *,
    actor: str,
    object_type: str,
    object_id: str,
    decision: str,
    reason: str,
    policy_version: str | None = None,
    details: dict | None = None,
    event_time: datetime | None = None,
) -> None:
    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            time=event_time or datetime.now(timezone.utc),
            actor=actor,
            object_type=object_type,
            object_id=object_id,
            decision=decision,
            reason=reason,
            policy_version=policy_version,
            details_json=details,
        )
    )


def _create_link_with_timeout_reconciliation(
    adapter: PaymentLinkAdapter,
    *,
    amount_paise: int,
    currency: str,
    reference_id: str,
    description: str,
) -> PaymentLinkResult:
    """Create link; if provider times out, reconcile via find_by_reference before retrying."""
    try:
        return adapter.create_standard_link(
            amount_paise=amount_paise,
            currency=currency,
            reference_id=reference_id,
            description=description,
        )
    except TimeoutError:
        existing = adapter.find_by_reference(reference_id)
        if existing is not None:
            return existing
        return adapter.create_standard_link(
            amount_paise=amount_paise,
            currency=currency,
            reference_id=reference_id,
            description=description,
        )


def execute_recovery_with_decision(
    db: Session,
    *,
    order_id: str,
    step: int,
    adapter: PaymentLinkAdapter,
    notifier: SimulatedNotificationSender,
    cfg: PolicyConfig | None = None,
    now_utc: datetime | None = None,
    approved_by_merchant: bool = False,
    incident_id: str | None = None,
    diagnosed_cause: str | None = None,
    diagnosis_uncertain: bool = False,
    healthy_alternative_available: bool | None = None,
    alternative_method: str | None = None,
) -> tuple[Action, PolicyDecision | None]:
    """Run full pre-send verification, policy evaluation, link creation, and simulated send."""
    cfg = cfg or PolicyConfig()
    now = now_utc or datetime.now(timezone.utc)
    idem_key = f"{order_id}:step_{step}"

    # 1. Action idempotency check (crash recovery / retry safety)
    existing = db.scalar(select(Action).where(Action.idempotency_key == idem_key))
    if existing is not None and existing.status in {"sent", "blocked", "rejected"}:
        return existing, None

    # 2. Re-fetch latest order & payment state
    order = db.get(Order, order_id)
    if order is None:
        raise ValueError(f"Order {order_id} not found")

    payments = db.scalars(
        select(Payment).where(Payment.order_id == order_id).order_by(Payment.updated_at.desc())
    ).all()
    latest_payment = payments[0] if payments else None
    if any(p.status == "CAPTURED" for p in payments):
        order.status = "paid"
        order.recovery_status = "completed"

    messages_sent_48h = int(
        db.scalar(
            select(func.count(Action.id)).where(
                Action.order_id == order_id, Action.status == "sent"
            )
        )
        or 0
    )

    created_at = order.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    hours_since = max(0.0, (now - created_at).total_seconds() / 3600.0)

    # Check active/resolved matching incident in DB if incident_id not explicitly passed
    active_incident = False
    incident_resolved = False
    if incident_id is not None:
        inc = db.get(Incident, incident_id)
        if inc is not None:
            active_incident = inc.status == "open"
            incident_resolved = inc.status == "resolved"
    elif latest_payment is not None:
        seg = latest_payment.segment_fields_json or {}
        open_incs = db.scalars(select(Incident).where(Incident.status == "open")).all()
        for inc in open_incs:
            if inc.segment_json.get("method") == seg.get("method"):
                inc_vpa = inc.segment_json.get("vpa_handle")
                if inc_vpa is None or inc_vpa == seg.get("vpa_handle"):
                    active_incident = True
                    incident_id = inc.id
                    break

    kill_switch = is_kill_switch_enabled(db)

    # Hold by default during active incidents (supported by our 30-seed held-out result
    # where holding outperforms immediate 50%-acceptance alternatives) unless explicitly overridden.
    healthy_alt_flag = bool(healthy_alternative_available) if healthy_alternative_available is not None else False
    alt_method_val = alternative_method if healthy_alt_flag else None

    # 3. Re-run deterministic policy engine immediately before execution
    inp = PolicyInput(
        order_id=order.id,
        amount_paise=order.amount,
        order_status=order.status,
        consent=order.consent,
        opted_out=order.opted_out,
        is_fraud_risk=False,
        messages_sent_48h=messages_sent_48h,
        hours_since_failure=hours_since,
        now_utc=now,
        error_reason=latest_payment.error_reason if latest_payment else None,
        error_source=(latest_payment.segment_fields_json or {}).get("error_source") if latest_payment else None,
        diagnosed_cause=diagnosed_cause,
        diagnosis_uncertain=diagnosis_uncertain,
        active_incident=active_incident,
        incident_resolved=incident_resolved,
        healthy_alternative_available=healthy_alt_flag,
        alternative_method=alt_method_val,
        kill_switch_enabled=kill_switch,
        approved_by_merchant=approved_by_merchant,
    )
    decision = evaluate_policy(inp, cfg)

    prev_status = existing.status if existing is not None else None
    if existing is None:
        action = Action(
            id=f"act_{uuid.uuid4().hex[:16]}",
            order_id=order.id,
            incident_id=incident_id,
            step=step,
            idempotency_key=idem_key,
            status="pending",
            link_id=None,
            decision_reason=decision.reason,
        )
        db.add(action)
        db.flush()
    else:
        action = existing
        action.incident_id = incident_id
        action.decision_reason = decision.reason

    # 4. If policy blocks or holds, never create a link or send notification
    if not decision.should_contact_customer:
        if decision.action == PolicyAction.HUMAN_REVIEW_NO_CONTACT:
            action.status = "pending_approval"
        elif decision.action in {
            PolicyAction.HOLD_UNTIL_RESOLUTION,
            PolicyAction.DEFER_QUIET_HOURS,
            PolicyAction.ALERT_MERCHANT_HOLD,
        }:
            action.status = "held"
        else:
            action.status = "blocked"
        if prev_status != action.status:
            _log_audit(
                db,
                actor="executor",
                object_type="action",
                object_id=action.id,
                decision=decision.action.value,
                reason=decision.reason,
                policy_version=cfg.policy_version,
                event_time=now,
            )
        db.commit()
        return action, decision

    # 5. Approval gate (high-value orders, etc.)
    if decision.requires_approval and not approved_by_merchant:
        action.status = "pending_approval"
        if prev_status != action.status:
            _log_audit(
                db,
                actor="executor",
                object_type="action",
                object_id=action.id,
                decision="pending_approval",
                reason=f"Approval required: {decision.reason}",
                policy_version=cfg.policy_version,
                event_time=now,
            )
        db.commit()
        return action, decision

    # 6. Check if link was already created (e.g. worker crashed after link creation before sending!)
    ref_id = f"{order.id}_s{step}"
    link_result: PaymentLinkResult | None = None
    if action.link_id:
        link_result = adapter.find_by_reference(ref_id)
    if link_result is None:
        existing_remote = adapter.find_by_reference(ref_id)
        if existing_remote is not None:
            link_result = existing_remote
        else:
            link_result = _create_link_with_timeout_reconciliation(
                adapter,
                amount_paise=order.amount,
                currency=order.currency,
                reference_id=ref_id,
                description=f"PulseRecover payment recovery for {order.id}",
            )

    action.link_id = link_result.link_id
    db.flush()

    # 7. Simulate notification delivery
    msg_text = (
        f"Complete your payment via {decision.suggested_method or 'Standard Payment Link'}: "
        f"{link_result.short_url}"
    )
    note = notifier.send(
        order_id=order.id,
        channel="simulated_whatsapp",
        message=msg_text,
        link_url=link_result.short_url,
    )

    action.status = "sent"
    order.recovery_status = "queued"
    _log_audit(
        db,
        actor="executor",
        object_type="action",
        object_id=action.id,
        decision="executed_recovery_send",
        reason=decision.reason,
        policy_version=cfg.policy_version,
        event_time=now,
        details={
            "link_id": link_result.link_id,
            "short_url": link_result.short_url,
            "notification_id": note.notification_id,
            "provider": link_result.provider,
        },
    )
    db.commit()
    return action, decision


def execute_recovery_for_order(db: Session, **kwargs) -> Action:
    """Backward-compatible wrapper returning only the persisted Action."""
    action, _ = execute_recovery_with_decision(db, **kwargs)
    return action
