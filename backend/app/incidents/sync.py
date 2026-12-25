"""Database-backed incident detection synchronization (open, update, and auto-resolve)."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import AuditLog, Incident, Payment
from backend.app.incidents.detector import AttemptSample, detect_incidents
from backend.app.incidents.detector_config import DetectorConfig


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def sync_detected_incidents(
    db: Session,
    cfg: DetectorConfig | None = None,
) -> dict[str, Any]:
    """Run causal detector over persisted Payments and sync open/resolved Incidents in DB."""
    cfg = cfg or DetectorConfig()
    payments = db.scalars(select(Payment)).all()
    if not payments:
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
    start_t = samples[0].timestamp
    end_t = samples[-1].timestamp + timedelta(minutes=cfg.step_minutes)
    summary = detect_incidents(samples, [], start_t, end_t, cfg=cfg)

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
            # Preserve any existing investigation payload while refreshing stats/resolution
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
                        reason=f"Segment {det.segment} returned to normal for {cfg.resolve_normal_windows} windows",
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
                reason=f"Detected anomaly on {det.segment}",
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
