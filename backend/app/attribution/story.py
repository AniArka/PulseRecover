"""Build a chronological One-Order Story View from verified DB records."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from backend.app.db.models import Action, AuditLog, Event, Incident, Job, Order, Payment
from backend.app.recovery.explain import (
    _describe_incident_target,
    explain_action_plain_text,
)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _fmt_ist(dt: datetime, tz_name: str = "Asia/Kolkata") -> str:
    return _as_utc(dt).astimezone(ZoneInfo(tz_name)).strftime("%H:%M IST")


def _fmt_inr(paise: int) -> str:
    rupees = paise / 100.0
    if rupees.is_integer():
        return f"₹{int(rupees):,}"
    return f"₹{rupees:,.2f}"


def _payment_origin(payment: Payment, events: list[Event]) -> str:
    for ev in events:
        if ev.source == "razorpay":
            payload_str = str(ev.payload_json)
            if payment.provider_payment_id in payload_str:
                return "real_test_mode"
    return "simulated"


def build_order_story(
    *,
    order: Order,
    payments: list[Payment],
    actions: list[Action],
    incidents: list[Incident],
    audits: list[AuditLog],
    pending_jobs_by_step: dict[int, Job],
    events: list[Event] | None = None,
    tz_name: str = "Asia/Kolkata",
) -> list[dict[str, Any]]:
    """Produce a top-to-bottom chronological story explaining one order's lifecycle."""
    events = events or []
    inc_by_id = {inc.id: inc for inc in incidents}
    steps: list[tuple[datetime, int, dict[str, Any]]] = []

    amt_text = _fmt_inr(order.amount)

    # 1. Payment attempts
    for p in payments:
        p_time = (
            datetime.fromtimestamp(int(p.provider_updated_at), tz=timezone.utc)
            if p.provider_updated_at and p.provider_updated_at > 0
            else _as_utc(p.updated_at)
        )
        seg = p.segment_fields_json or {}
        method_label = (p.method or "UPI").upper()
        target = seg.get("vpa_handle") or seg.get("bank")
        on_suffix = f" on {target}" if target else ""
        origin = _payment_origin(p, events)

        if p.status == "FAILED":
            steps.append((
                p_time,
                10,
                {
                    "time": p_time.isoformat(),
                    "time_ist": _fmt_ist(p_time, tz_name),
                    "label": "Failed",
                    "summary": f"{method_label} payment of {amt_text} failed{on_suffix}.",
                    "origin": origin,
                    "details": {
                        "payment_id": p.id,
                        "provider_payment_id": p.provider_payment_id,
                        "error_code": p.error_code,
                        "error_reason": p.error_reason,
                    },
                },
            ))
        elif p.status == "CAPTURED":
            steps.append((
                p_time,
                60,
                {
                    "time": p_time.isoformat(),
                    "time_ist": _fmt_ist(p_time, tz_name),
                    "label": "Paid",
                    "summary": f"Payment captured ({method_label}{on_suffix}); original order closed.",
                    "origin": origin,
                    "details": {
                        "payment_id": p.id,
                        "provider_payment_id": p.provider_payment_id,
                        "order_id": order.id,
                    },
                },
            ))

    # 2. Linked incidents (opened and resolved)
    for inc in incidents:
        seg = inc.segment_json or {}
        method_label = str(seg.get("method") or "payment").upper()
        target = seg.get("vpa_handle") or seg.get("bank")
        target_txt = f" on {target}" if target else ""
        ev_signals = (inc.evidence_json or {}).get("signal_types") or []
        is_real_dt = inc.detector_version != "sim_downtime_v1" and any(
            ev.source == "razorpay" and ev.type.startswith("payment.downtime.") for ev in events
        )
        inc_origin = "real_test_mode" if is_real_dt else "simulated"

        inc_start = _as_utc(inc.started_at)
        steps.append((
            inc_start,
            20,
            {
                "time": inc_start.isoformat(),
                "time_ist": _fmt_ist(inc_start, tz_name),
                "label": "Incident",
                "summary": f"{method_label} downtime{target_txt} detected ({', '.join(ev_signals) or 'anomaly'}).",
                "origin": inc_origin,
                "details": {"incident_id": inc.id, "segment": seg, "detector_version": inc.detector_version},
            },
        ))
        if inc.resolved_at is not None:
            inc_end = _as_utc(inc.resolved_at)
            steps.append((
                inc_end,
                40,
                {
                    "time": inc_end.isoformat(),
                    "time_ist": _fmt_ist(inc_end, tz_name),
                    "label": "Resolved",
                    "summary": f"Downtime{target_txt} resolved.",
                    "origin": inc_origin,
                    "details": {"incident_id": inc.id},
                },
            ))

    # 3. Recovery actions and audit milestones (holds, approvals, sends)
    for act in actions:
        act_audits = [a for a in audits if a.object_type == "action" and a.object_id == act.id]
        linked_inc = inc_by_id.get(act.incident_id) if act.incident_id else None
        pending_job = pending_jobs_by_step.get(act.step)

        # Include intermediate hold/approval audit steps if the action later sent
        if act.status == "sent":
            for au in act_audits:
                if au.decision in {"hold_until_resolution", "defer_quiet_hours", "pending_approval"}:
                    au_t = _as_utc(au.time)
                    lbl = "Needs Review" if au.decision == "pending_approval" else "Held"
                    if au.decision == "hold_until_resolution":
                        summary = f"Held: {_describe_incident_target(linked_inc)}."
                    elif au.decision == "defer_quiet_hours":
                        summary = "Waiting: no messages from 21:00 to 09:00."
                    else:
                        summary = au.reason
                    steps.append((
                        au_t,
                        30,
                        {
                            "time": au_t.isoformat(),
                            "time_ist": _fmt_ist(au_t, tz_name),
                            "label": lbl,
                            "summary": summary,
                            "origin": "simulated",
                            "details": {"action_id": act.id, "decision": au.decision},
                        },
                    ))
            send_audit = next((a for a in reversed(act_audits) if a.decision == "executed_recovery_send"), None)
            send_t = _as_utc(send_audit.time) if send_audit else _as_utc(act.created_at)
            send_details = (send_audit.details_json or {}) if send_audit else {}
            send_origin = "real_test_mode" if send_details.get("provider") == "razorpay_test" else "simulated"
            steps.append((
                send_t,
                50,
                {
                    "time": send_t.isoformat(),
                    "time_ist": _fmt_ist(send_t, tz_name),
                    "label": "Sent",
                    "summary": "Payment Link sent (simulated message).",
                    "origin": send_origin,
                    "details": {
                        "action_id": act.id,
                        "step": act.step,
                        "link_id": act.link_id,
                        **send_details,
                    },
                },
            ))
        else:
            why_text = explain_action_plain_text(act, linked_inc, pending_job, tz_name)
            act_t = _as_utc(act_audits[-1].time) if act_audits else _as_utc(act.created_at)
            lbl = (
                "Needs Review"
                if act.status == "pending_approval"
                else "Held"
                if act.status == "held"
                else "Stopped"
            )
            steps.append((
                act_t,
                30,
                {
                    "time": act_t.isoformat(),
                    "time_ist": _fmt_ist(act_t, tz_name),
                    "label": lbl,
                    "summary": why_text,
                    "origin": "simulated",
                    "details": {
                        "action_id": act.id,
                        "step": act.step,
                        "status": act.status,
                        "decision_reason": act.decision_reason,
                    },
                },
            ))

    # 4. Late failure blocked after payment
    for au in audits:
        if au.decision in {"block_regression", "keep_paid"}:
            au_t = _as_utc(au.time)
            steps.append((
                au_t,
                70,
                {
                    "time": au_t.isoformat(),
                    "time_ist": _fmt_ist(au_t, tz_name),
                    "label": "Late Failure Blocked",
                    "summary": "Late failure webhook arrived after payment; ignored so order stays paid.",
                    "origin": "simulated",
                    "details": {"audit_id": au.id, "reason": au.reason},
                },
            ))

    steps.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in steps]
