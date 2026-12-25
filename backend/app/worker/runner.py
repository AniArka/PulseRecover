"""Database-backed durable job worker with atomic leases and dead-lettering."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session

from backend.app.db.models import Event, Job
from backend.app.payments.normalizer import normalize_payment_event
from backend.app.payments.reconciler import ProviderStateFetcher, apply_payment_event

MAX_JOB_ATTEMPTS = 5
LEASE_SECONDS = 30


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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
        .order_by(Job.created_at.asc())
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
) -> None:
    """Execute a claimed job idempotently and update status or dead-letter."""
    try:
        if job.job_type == "process_event":
            event_id = job.payload_json["event_id"]
            event = db.get(Event, event_id)
            if event is not None and event.processed_at is None:
                norm = normalize_payment_event(
                    source=event.source,
                    event_type=event.type,
                    payload=event.payload_json,
                )
                if norm is not None:
                    apply_payment_event(db, norm, provider_fetcher=provider_fetcher)
                event.processed_at = _utcnow()

        job.status = "completed"
        job.lease_until = None
        db.commit()
    except Exception as exc:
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
) -> int:
    """Claim and process up to max_jobs queued jobs. Useful for tests and batch runs."""
    processed = 0
    while processed < max_jobs:
        job = claim_next_job(db)
        if job is None:
            break
        process_job(db, job, provider_fetcher=provider_fetcher)
        processed += 1
    return processed
