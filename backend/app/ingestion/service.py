"""Transactional event ingestion and deduplication."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.db.models import Event, Job
from backend.app.ingestion.signature import redact_payload


@dataclass(frozen=True)
class IngestionResult:
    event_id: str
    job_id: str | None
    duplicate: bool


def compute_fingerprint(source: str, event_type: str, payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 fallback fingerprint for an event."""
    canonical = json.dumps(
        {"source": source, "type": event_type, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def ingest_event(
    db: Session,
    *,
    source: str,
    event_type: str,
    payload: dict[str, Any],
    provider_event_id: str | None = None,
    job_type: str = "process_event",
    run_after: datetime | None = None,
) -> IngestionResult:
    """Persist an event and its processing job atomically, deduplicating repeats.

    Checks both ``provider_event_id`` (when present) and ``fingerprint`` so
    at-least-once webhook deliveries never enqueue duplicate business work.
    """
    redacted = redact_payload(payload)
    fingerprint = compute_fingerprint(source, event_type, redacted)

    if provider_event_id:
        existing = db.scalar(select(Event).where(Event.provider_event_id == provider_event_id))
        if existing is not None:
            return IngestionResult(event_id=existing.id, job_id=None, duplicate=True)

    existing_fp = db.scalar(select(Event).where(Event.fingerprint == fingerprint))
    if existing_fp is not None:
        return IngestionResult(event_id=existing_fp.id, job_id=None, duplicate=True)

    event_id = f"evt_{uuid.uuid4().hex[:16]}"
    job_id = f"job_{uuid.uuid4().hex[:16]}"

    event = Event(
        id=event_id,
        provider_event_id=provider_event_id,
        fingerprint=fingerprint,
        source=source,
        type=event_type,
        payload_json=redacted,
    )
    job = Job(
        id=job_id,
        job_type=job_type,
        payload_json={"event_id": event_id, "source": source, "event_type": event_type},
        status="pending",
        run_after=run_after or datetime.now(timezone.utc),
    )

    try:
        db.add(event)
        db.add(job)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = None
        if provider_event_id:
            existing = db.scalar(select(Event).where(Event.provider_event_id == provider_event_id))
        if existing is None:
            existing = db.scalar(select(Event).where(Event.fingerprint == fingerprint))
        if existing is not None:
            return IngestionResult(event_id=existing.id, job_id=None, duplicate=True)
        raise

    return IngestionResult(event_id=event_id, job_id=job_id, duplicate=False)
