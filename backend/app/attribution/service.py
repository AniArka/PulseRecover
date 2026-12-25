"""Outcome attribution and dashboard metrics aggregation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.db.models import Action, Incident, Order, Payment
from backend.app.recovery.executor import is_kill_switch_enabled


def _load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def compute_dashboard_metrics(db: Session) -> dict[str, Any]:
    """Compute live single-merchant metrics from the 7 core tables plus frozen eval reports."""
    total_attempts = int(db.scalar(select(func.count(Payment.id))) or 0)
    failed_attempts = int(
        db.scalar(select(func.count(Payment.id)).where(Payment.status == "FAILED")) or 0
    )
    failure_rate = round(failed_attempts / total_attempts, 4) if total_attempts else 0.0

    open_incidents = int(
        db.scalar(select(func.count(Incident.id)).where(Incident.status == "open")) or 0
    )
    resolved_incidents = int(
        db.scalar(select(func.count(Incident.id)).where(Incident.status == "resolved")) or 0
    )

    unpaid_orders = db.scalars(select(Order).where(Order.status == "unpaid")).all()
    paid_orders = db.scalars(select(Order).where(Order.status == "paid")).all()

    # Count recovered orders as orders that became paid after having at least one failed attempt
    failed_order_ids = set(
        db.scalars(select(Payment.order_id).where(Payment.status == "FAILED")).all()
    )
    recovered_orders = [o for o in paid_orders if o.id in failed_order_ids]

    at_risk_gmv_paise = sum(o.amount for o in unpaid_orders if o.id in failed_order_ids)
    recovered_gmv_paise = sum(o.amount for o in recovered_orders)

    messages_sent = int(
        db.scalar(select(func.count(Action.id)).where(Action.status == "sent")) or 0
    )
    held_or_blocked = int(
        db.scalar(
            select(func.count(Action.id)).where(Action.status.in_(["held", "blocked", "rejected"]))
        )
        or 0
    )
    pending_approvals = int(
        db.scalar(select(func.count(Action.id)).where(Action.status == "pending_approval")) or 0
    )

    heldout_report = _load_json_if_exists(Path("evaluation/reports/phase5_heldout_report.json"))
    v3_report = _load_json_if_exists(Path("evaluation/reports/groq_vs_rules_v3.json"))
    investigator_report = (
        (v3_report if v3_report and v3_report.get("live_groq_llm") is not None else None)
        or _load_json_if_exists(Path("evaluation/reports/groq_vs_rules_v2.json"))
        or _load_json_if_exists(Path("evaluation/reports/groq_vs_rules_benchmark.json"))
    )

    return {
        "live": {
            "total_attempts": total_attempts,
            "failed_attempts": failed_attempts,
            "failure_rate": failure_rate,
            "open_incidents": open_incidents,
            "resolved_incidents": resolved_incidents,
            "affected_orders": len(failed_order_ids),
            "at_risk_gmv_inr": round(at_risk_gmv_paise / 100.0, 2),
            "recovered_orders": len(recovered_orders),
            "recovered_gmv_inr": round(recovered_gmv_paise / 100.0, 2),
            "messages_sent": messages_sent,
            "held_or_blocked_actions": held_or_blocked,
            "pending_approvals": pending_approvals,
            "kill_switch_enabled": is_kill_switch_enabled(db),
        },
        "evaluation": heldout_report,
        "investigator_benchmark": investigator_report,
    }
