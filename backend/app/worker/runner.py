"""Database-backed durable job worker with atomic leases, recovery scheduling, and auto-detection."""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import Settings, get_settings
from backend.app.db.models import Event, Incident, Job, Order, Payment
from backend.app.incidents.sync import sync_detected_incidents
from backend.app.payments.normalizer import normalize_payment_event
from backend.app.payments.reconciler import ProviderStateFetcher, apply_payment_event
from backend.app.policies.policy_config import PolicyConfig
from backend.app.recovery.executor import execute_recovery_with_decision
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import (
    PaymentLinkAdapter,
    RazorpayPaymentLinkAdapter,
    SimulatedPaymentLinkAdapter,
)
from backend.app.recovery.scheduling import enqueue_recovery_job, schedule_followup_or_recheck

logger = logging.getLogger(__name__)

MAX_JOB_ATTEMPTS = 5
LEASE_SECONDS = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def build_default_adapter(settings: Settings) -> PaymentLinkAdapter:
    if (
        settings.razorpay_key_id.startswith("rzp_test_")
        and settings.razorpay_key_secret
        and "xxxx" not in settings.razorpay_key_id
    ):
        return RazorpayPaymentLinkAdapter(settings.razorpay_key_id, settings.razorpay_key_secret)
    return SimulatedPaymentLinkAdapter()


def _extract_diagnosis_for_order(
    db: Session,
    order_id: str,
) -> tuple[str | None, str | None, bool]:
    """Look up matching incident and its validated AI/rules diagnosis for an order."""
    payments = db.scalars(
        select(Payment).where(Payment.order_id == order_id).order_by(Payment.updated_at.desc())
    ).all()
    if not payments:
        return None, None, False
    seg = payments[0].segment_fields_json or {}
    incidents = db.scalars(select(Incident).order_by(Incident.started_at.desc())).all()
    for inc in incidents:
        if inc.segment_json.get("method") != seg.get("method"):
            continue
        inc_vpa = inc.segment_json.get("vpa_handle")
        if inc_vpa is not None and inc_vpa != seg.get("vpa_handle"):
            continue
        inv = (inc.evidence_json or {}).get("investigation") or {}
        out = inv.get("output") or {}
        cause = out.get("cause")
        uncertain = (
            bool(out.get("human_review_required"))
            or bool(out.get("contradictory_evidence_ids"))
            or (cause == "unclear")
        )
        return inc.id, cause, uncertain
    return None, None, False


def claim_next_job(db: Session, now: datetime | None = None) -> Job | None:
    """Atomically claim one eligible pending or expired-lease job."""
    now = now or _utcnow()
    lease_until = now + timedelta(seconds=LEASE_SECONDS)

    candidate_id = db.scalar(
        select(Job.id)
        .where(
            and_(
                Job.run_after <= now,
                or_(
                    Job.status == "pending",
                    and_(Job.status == "leased", Job.lease_until < now),
                ),
            )
        )
        .order_by(Job.job_type.asc(), Job.run_after.asc(), Job.created_at.asc())
        .limit(1)
    )
    if candidate_id is None:
        return None

    result = db.execute(
        update(Job)
        .where(
            and_(
                Job.id == candidate_id,
                or_(
                    Job.status == "pending",
                    and_(Job.status == "leased", Job.lease_until < now),
                ),
            )
        )
        .values(status="leased", lease_until=lease_until, attempts=Job.attempts + 1)
    )
    if result.rowcount != 1:
        db.rollback()
        return None

    db.commit()
    return db.get(Job, candidate_id)


def process_job(
    db: Session,
    job: Job,
    provider_fetcher: ProviderStateFetcher | None = None,
    adapter: PaymentLinkAdapter | None = None,
    notifier: SimulatedNotificationSender | None = None,
    now: datetime | None = None,
) -> None:
    """Execute a claimed job idempotently and update status or dead-letter."""
    settings = get_settings()
    cfg = PolicyConfig()
    eff_now = now or _utcnow()
    try:
        if job.job_type == "process_event":
            event_id = job.payload_json["event_id"]
            event = db.get(Event, event_id)
            if event is not None and event.processed_at is None:
                if event.type.startswith("payment.downtime."):
                    event.processed_at = eff_now
                    db.flush()
                    sync_detected_incidents(db)
                else:
                    norm = normalize_payment_event(
                        source=event.source,
                        event_type=event.type,
                        payload=event.payload_json,
                    )
                    if norm is not None:
                        res = apply_payment_event(db, norm, provider_fetcher=provider_fetcher)
                        if (
                            res.payment_status == "FAILED"
                            and res.order_status == "unpaid"
                            and res.recovery_status == "eligible"
                        ):
                            run_at = eff_now + timedelta(seconds=max(1, settings.recovery_delay_seconds))
                            enqueue_recovery_job(db, res.order_id, step=1, run_after=run_at)
                    event.processed_at = eff_now

        elif job.job_type == "schedule_recovery":
            order_id = job.payload_json["order_id"]
            step = int(job.payload_json.get("step", 1))
            approved_by_merchant = bool(job.payload_json.get("approved_by_merchant", False))
            order = db.get(Order, order_id)
            if order is not None and order.status == "unpaid":
                inc_id, diag_cause, diag_uncertain = _extract_diagnosis_for_order(db, order_id)
                eff_adapter = adapter or build_default_adapter(settings)
                eff_notifier = notifier or SimulatedNotificationSender()
                action, decision = execute_recovery_with_decision(
                    db,
                    order_id=order_id,
                    step=step,
                    adapter=eff_adapter,
                    notifier=eff_notifier,
                    cfg=cfg,
                    now_utc=eff_now,
                    approved_by_merchant=approved_by_merchant,
                    incident_id=inc_id,
                    diagnosed_cause=diag_cause,
                    diagnosis_uncertain=diag_uncertain,
                )
                schedule_followup_or_recheck(
                    db,
                    order_id=order_id,
                    step=step,
                    action=action,
                    decision=decision,
                    now_utc=eff_now,
                    cfg=cfg,
                    approved_by_merchant=approved_by_merchant,
                    exclude_job_id=job.id,
                )

        job.status = "completed"
        job.lease_until = None
        db.commit()
    except Exception as exc:
        logger.exception("Job %s (%s) failed: %s", job.id, job.job_type, exc)
        db.rollback()
        refreshed = db.get(Job, job.id)
        if refreshed is not None:
            refreshed.last_error = str(exc)[:500]
            refreshed.lease_until = None
            if refreshed.attempts >= MAX_JOB_ATTEMPTS:
                refreshed.status = "dead_letter"
            else:
                refreshed.status = "pending"
                refreshed.run_after = _utcnow() + timedelta(seconds=2 ** refreshed.attempts)
            db.commit()


def drain_jobs(
    db: Session,
    max_jobs: int = 100,
    provider_fetcher: ProviderStateFetcher | None = None,
    adapter: PaymentLinkAdapter | None = None,
    notifier: SimulatedNotificationSender | None = None,
    now: datetime | None = None,
) -> int:
    """Claim and process up to max_jobs eligible queued jobs."""
    processed = 0
    while processed < max_jobs:
        job = claim_next_job(db, now=now)
        if job is None:
            break
        process_job(
            db,
            job,
            provider_fetcher=provider_fetcher,
            adapter=adapter,
            notifier=notifier,
            now=now,
        )
        processed += 1
    return processed


async def run_worker_loop(
    session_factory: sessionmaker[Session],
    stop_event: asyncio.Event,
    poll_interval_seconds: float = 0.5,
    adapter: PaymentLinkAdapter | None = None,
    notifier: SimulatedNotificationSender | None = None,
    detect_every_ticks: int = 10,
) -> None:
    """Async background worker loop that drains jobs and runs periodic incident detection."""
    tick = 0
    while not stop_event.is_set():
        tick += 1
        try:
            with session_factory() as db:
                drain_jobs(db, max_jobs=20, adapter=adapter, notifier=notifier)
                if detect_every_ticks > 0 and tick % detect_every_ticks == 0:
                    sync_detected_incidents(db)
        except Exception:
            logger.exception("Background worker tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval_seconds)
        except asyncio.TimeoutError:
            pass
