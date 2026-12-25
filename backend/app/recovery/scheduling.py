"""Shared recovery job queueing and re-scheduling helpers used by both worker and API."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import Action, Job
from backend.app.policies.engine import PolicyAction, PolicyDecision
from backend.app.policies.policy_config import PolicyConfig


def enqueue_recovery_job(
    db: Session,
    order_id: str,
    step: int,
    run_after: datetime,
    *,
    approved_by_merchant: bool = False,
    exclude_job_id: str | None = None,
) -> Job:
    """Queue or update a bounded recovery execution job for (order_id, step)."""
    existing_pending = db.scalars(
        select(Job).where(Job.job_type == "schedule_recovery", Job.status.in_(["pending", "leased"]))
    ).all()
    for j in existing_pending:
        if exclude_job_id and j.id == exclude_job_id:
            continue
        if j.payload_json.get("order_id") == order_id and int(j.payload_json.get("step", 1)) == step:
            if j.status == "pending":
                payload = dict(j.payload_json)
                if approved_by_merchant:
                    payload["approved_by_merchant"] = True
                j.payload_json = payload
                existing_run = j.run_after.replace(tzinfo=run_after.tzinfo) if j.run_after.tzinfo is None else j.run_after
                j.run_after = min(existing_run, run_after)
            return j

    job = Job(
        id=f"job_{uuid.uuid4().hex[:16]}",
        job_type="schedule_recovery",
        payload_json={
            "order_id": order_id,
            "step": step,
            "approved_by_merchant": approved_by_merchant,
        },
        status="pending",
        run_after=run_after,
    )
    db.add(job)
    return job


def schedule_followup_or_recheck(
    db: Session,
    *,
    order_id: str,
    step: int,
    action: Action,
    decision: PolicyDecision | None,
    now_utc: datetime,
    cfg: PolicyConfig | None = None,
    approved_by_merchant: bool = False,
    exclude_job_id: str | None = None,
) -> Job | None:
    """Shared re-queueing logic for holds, quiet-hours deferrals, and step-2 follow-ups."""
    if decision is None:
        return None
    cfg = cfg or PolicyConfig()

    if decision.action == PolicyAction.DEFER_QUIET_HOURS:
        next_t = (
            decision.defer_until + timedelta(seconds=5)
            if decision.defer_until is not None
            else now_utc + timedelta(minutes=30)
        )
        return enqueue_recovery_job(
            db,
            order_id,
            step=step,
            run_after=next_t,
            approved_by_merchant=approved_by_merchant,
            exclude_job_id=exclude_job_id,
        )

    if decision.action == PolicyAction.HOLD_UNTIL_RESOLUTION:
        return enqueue_recovery_job(
            db,
            order_id,
            step=step,
            run_after=now_utc + timedelta(minutes=30),
            approved_by_merchant=approved_by_merchant,
            exclude_job_id=exclude_job_id,
        )

    if (
        action.status == "sent"
        and step < cfg.max_messages_48h
        and decision.action != PolicyAction.SEND_REMINDER_LINK
    ):
        return enqueue_recovery_job(
            db,
            order_id,
            step=step + 1,
            run_after=now_utc + timedelta(hours=cfg.followup_delay_hours),
            approved_by_merchant=False,
            exclude_job_id=exclude_job_id,
        )

    return None
