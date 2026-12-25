"""Database-backed incident detection synchronization (open, update, and auto-resolve)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog, Event, Incident, Payment
from backend.app.incidents.detector import AttemptSample, detect_incidents
from backend.app.incidents.detector_config import DetectorConfig
from backend.app.incidents.downtime import (
    NormalizedDowntimeSignal,
    normalize_razorpay_downtime_webhook,
)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def load_downtime_signals_from_events(db: Session) -> list[NormalizedDowntimeSignal]:
    """Load and merge Razorpay payment.downtime.* webhook events from the Event ledger."""
    events = db.scalars(
        select(Event)
        .where(Event.type.like("payment.downtime.%"))
        .order_by(Event.received_at.asc())
    ).all()
    by_id: dict[str, NormalizedDowntimeSignal] = {}
    for ev in events:
        sig = normalize_razorpay_downtime_webhook(ev.payload_json)
        if sig is None:
            continue
        prev = by_id.get(sig.downtime_id)
        if prev is None:
            by_id[sig.downtime_id] = sig
        else:
            by_id[sig.downtime_id] = NormalizedDowntimeSignal(
                downtime_id=sig.downtime_id,
                source=sig.source,
                method=sig.method,
                vpa_handle=sig.vpa_handle or prev.vpa_handle,
                bank=sig.bank or prev.bank,
                issuer=sig.issuer or prev.issuer,
                started_at=min(prev.started_at, sig.started_at),
                resolved_at=sig.resolved_at or prev.resolved_at,
                severity=sig.severity,
            )
    return list(by_id.values())


def sync_detected_incidents(
    db: Session,
    cfg: DetectorConfig | None = None,
) -> dict[str, Any]:
    """Run causal detector over persisted Payments and downtime Events and sync Incidents in DB."""
    cfg = cfg or DetectorConfig()
    payments = db.scalars(select(Payment)).all()
    downtimes = load_downtime_signals_from_events(db)

    if not payments and not downtimes:
        return {"detected": 0, "resolved": 0, "incident_ids": [], "resolved_ids": []}

    samples: list[AttemptSample] = []
    for p in payments:
        seg = p.segment_fields_json or {}
        if p.provider_updated_at and p.provider_updated_at > 0:
            ts = datetime.fromtimestamp(int(p.provider_updated_at), tz=timezone.utc)
        else:
            ts = _as_utc(p.updated_at)
        samples.append(
            AttemptSample(
                timestamp=ts,
                method=p.method or "upi",
                vpa_handle=seg.get("vpa_handle"),
                bank=seg.get("bank"),
                failed=(p.status == "FAILED"),
                error_reason=p.error_reason,
                error_source=seg.get("error_source"),
            )
        )

    samples.sort(key=lambda s: s.timestamp)
    time_candidates: list[datetime] = []
    if samples:
        time_candidates.extend([samples[0].timestamp, samples[-1].timestamp])
    for dt in downtimes:
        time_candidates.append(dt.started_at)
        if dt.resolved_at is not None:
            time_candidates.append(dt.resolved_at)

    start_t = min(time_candidates) - timedelta(minutes=cfg.step_minutes)
    end_t = max(time_candidates) + timedelta(minutes=cfg.step_minutes)
    summary = detect_incidents(samples, downtimes, start_t, end_t, cfg=cfg)

    existing_incidents = db.scalars(select(Incident)).all()
    created_ids: list[str] = []
    resolved_ids: list[str] = []

    for det in summary.incidents:
        match: Incident | None = None
        for ex in existing_incidents:
            if ex.segment_json != det.segment:
                continue
            ex_start = _as_utc(ex.started_at)
            if ex.status == "open" or abs((ex_start - det.detected_at).total_seconds()) < 1800:
                match = ex
                break

        if match is not None:
            merged_ev = dict(match.evidence_json or {})
            existing_inv = merged_ev.get("investigation")
            merged_ev.update(det.evidence)
            if existing_inv is not None:
                merged_ev["investigation"] = existing_inv
            match.evidence_json = merged_ev

            if match.status == "open" and det.resolved_at is not None:
                match.status = "resolved"
                match.resolved_at = det.resolved_at
                resolved_ids.append(match.id)
                db.add(
                    AuditLog(
                        id=f"aud_{uuid.uuid4().hex[:16]}",
                        actor="detector",
                        object_type="incident",
                        object_id=match.id,
                        decision="incident_resolved",
                        reason=f"Segment {det.segment} resolved",
                    )
                )
            continue

        inc = Incident(
            id=f"inc_db_{uuid.uuid4().hex[:12]}",
            segment_json=det.segment,
            started_at=det.detected_at,
            resolved_at=det.resolved_at,
            status=det.status,
            detector_version=det.detector_version,
            evidence_json=det.evidence,
        )
        db.add(inc)
        existing_incidents.append(inc)
        created_ids.append(inc.id)
        db.add(
            AuditLog(
                id=f"aud_{uuid.uuid4().hex[:16]}",
                actor="detector",
                object_type="incident",
                object_id=inc.id,
                decision="incident_opened" if det.status == "open" else "incident_detected_resolved",
                reason=f"Detected incident on {det.segment} via {det.signal_types}",
            )
        )

    if created_ids or resolved_ids or summary.incidents:
        db.commit()

    return {
        "detected": len(created_ids),
        "resolved": len(resolved_ids),
        "incident_ids": created_ids,
        "resolved_ids": resolved_ids,
    }
