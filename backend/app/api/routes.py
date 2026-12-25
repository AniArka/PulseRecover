"""FastAPI routes for webhooks, simulator, incidents, recovery, audit, and metrics."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.attribution.service import compute_dashboard_metrics
from backend.app.config import Settings, get_settings
from backend.app.db.models import Action, AuditLog, Event, Incident, Order, Payment
from backend.app.db.session import get_db
from backend.app.incidents.detector import AttemptSample, detect_incidents
from backend.app.incidents.downtime import NormalizedDowntimeSignal
from backend.app.ingestion.service import ingest_event
from backend.app.ingestion.signature import verify_razorpay_signature
from backend.app.investigator.agent import InvestigatorAgent
from backend.app.investigator.groq_client import GroqInvestigatorClient
from backend.app.investigator.tools import IncidentEvidenceBundle
from backend.app.recovery.executor import (
    execute_recovery_for_order,
    set_kill_switch,
)
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import (
    PaymentLinkAdapter,
    RazorpayPaymentLinkAdapter,
    SimulatedPaymentLinkAdapter,
)
from backend.app.worker.runner import drain_jobs

router = APIRouter()

_SHARED_SIM_ADAPTER = SimulatedPaymentLinkAdapter()
_SHARED_NOTIFIER = SimulatedNotificationSender()


def get_payment_link_adapter(settings: Settings = Depends(get_settings)) -> PaymentLinkAdapter:
    if (
        settings.razorpay_key_id.startswith("rzp_test_")
        and settings.razorpay_key_secret
        and "xxxx" not in settings.razorpay_key_id
    ):
        return RazorpayPaymentLinkAdapter(settings.razorpay_key_id, settings.razorpay_key_secret)
    return _SHARED_SIM_ADAPTER


def get_notifier() -> SimulatedNotificationSender:
    return _SHARED_NOTIFIER


def get_investigator_agent(settings: Settings = Depends(get_settings)) -> InvestigatorAgent:
    if (
        settings.ai_provider.lower() == "groq"
        and settings.groq_api_key
        and "xxxx" not in settings.groq_api_key
    ):
        return InvestigatorAgent(
            llm_client=GroqInvestigatorClient(
                api_key=settings.groq_api_key,
                base_url=settings.groq_base_url,
                model=settings.groq_model,
            )
        )
    return InvestigatorAgent(llm_client=None)


def get_now_utc() -> datetime:
    """Return current UTC time (overridable in time-sensitive tests)."""
    return datetime.now(timezone.utc)


class SimulatorEventRequest(BaseModel):
    event_type: str = Field(..., examples=["payment.failed", "payment.captured"])
    provider_event_id: str | None = None
    payload: dict[str, Any]


class SimulatorDowntimeRequest(BaseModel):
    method: str = "upi"
    vpa_handle: str | None = "oksbi"
    bank: str | None = None
    severity: str = "high"
    status: str = "started"  # started | resolved


class KillSwitchRequest(BaseModel):
    enabled: bool


def _require_admin(
    x_admin_key: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    if not x_admin_key or x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="Unauthorized")


def _require_dev_simulator(
    x_simulator_key: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    if not settings.is_dev:
        raise HTTPException(status_code=403, detail="Simulator endpoints are disabled outside development")
    if not x_simulator_key or x_simulator_key != settings.simulator_api_key:
        raise HTTPException(status_code=401, detail="Unauthorized simulator request")


@router.get("/health/live")
def health_live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready(db: Session = Depends(get_db)) -> dict[str, str]:
    db.execute(text("SELECT 1"))
    return {"status": "ready"}


@router.post("/webhooks/razorpay")
async def receive_razorpay_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
    x_razorpay_event_id: str | None = Header(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    raw_body = await request.body()
    if not settings.razorpay_webhook_secret:
        raise HTTPException(status_code=500, detail="Webhook secret not configured")

    if not verify_razorpay_signature(raw_body, x_razorpay_signature, settings.razorpay_webhook_secret):
        raise HTTPException(status_code=400, detail="Invalid Razorpay webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    event_type = payload.get("event")
    if not isinstance(event_type, str) or not event_type:
        raise HTTPException(status_code=400, detail="Missing event type")

    res = ingest_event(
        db,
        source="razorpay",
        event_type=event_type,
        payload=payload,
        provider_event_id=x_razorpay_event_id,
    )
    return {"accepted": True, "event_id": res.event_id, "duplicate": res.duplicate}


@router.post("/dev/simulator/events", dependencies=[Depends(_require_dev_simulator)])
def receive_simulator_event(
    body: SimulatorEventRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    res = ingest_event(
        db,
        source="simulator",
        event_type=body.event_type,
        payload=body.payload,
        provider_event_id=body.provider_event_id,
    )
    drain_jobs(db, max_jobs=20)
    return {"accepted": True, "source": "simulator", "event_id": res.event_id, "duplicate": res.duplicate}


@router.post("/dev/simulator/downtime", dependencies=[Depends(_require_dev_simulator)])
def inject_simulator_downtime(
    body: SimulatorDowntimeRequest,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    seg: dict[str, Any] = {"method": body.method}
    if body.vpa_handle:
        seg["vpa_handle"] = body.vpa_handle
    if body.bank:
        seg["bank"] = body.bank

    if body.status == "resolved":
        open_incs = db.scalars(select(Incident).where(Incident.status == "open")).all()
        resolved_ids = []
        for inc in open_incs:
            if inc.segment_json == seg:
                inc.status = "resolved"
                inc.resolved_at = now
                resolved_ids.append(inc.id)
                db.add(
                    AuditLog(
                        id=f"aud_{uuid.uuid4().hex[:16]}",
                        actor="simulator",
                        object_type="incident",
                        object_id=inc.id,
                        decision="incident_resolved",
                        reason="Simulated downtime resolved",
                    )
                )
        db.commit()
        return {"status": "resolved", "incident_ids": resolved_ids}

    inc = Incident(
        id=f"inc_sim_{uuid.uuid4().hex[:12]}",
        segment_json=seg,
        started_at=now,
        resolved_at=None,
        status="open",
        detector_version="sim_downtime_v1",
        evidence_json={
            "signal_types": ["provider_downtime"],
            "source": "simulator",
            "severity": body.severity,
            "note": "Simulated provider downtime signal",
        },
    )
    db.add(inc)
    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            actor="simulator",
            object_type="incident",
            object_id=inc.id,
            decision="incident_opened",
            reason=f"Simulated downtime started on {seg}",
        )
    )
    db.commit()
    return {"status": "open", "incident_id": inc.id, "segment": seg}


@router.post("/dev/simulator/seed-demo", dependencies=[Depends(_require_dev_simulator)])
def seed_demo_scenario(
    db: Session = Depends(get_db),
    adapter: PaymentLinkAdapter = Depends(get_payment_link_adapter),
    notifier: SimulatedNotificationSender = Depends(get_notifier),
    agent: InvestigatorAgent = Depends(get_investigator_agent),
    now_utc: datetime = Depends(get_now_utc),
) -> dict[str, Any]:
    """Generate realistic baseline + spike attempts, run detector & investigator, and execute recovery."""
    now = now_utc
    batch_tag = uuid.uuid4().hex[:6]

    # 1. Generate 120 baseline attempts over prior 2h (8.3% failure) directly into orders/payments
    base_start = now - timedelta(minutes=135)
    for i in range(120):
        ts_i = int((base_start + timedelta(seconds=i * 60)).timestamp())
        oid = f"ord_base_{batch_tag}_{i}"
        db.add(Order(id=oid, provider_order_id=f"pord_base_{batch_tag}_{i}", amount=95_000, currency="INR", status="paid" if i % 12 != 0 else "unpaid", recovery_status="completed" if i % 12 != 0 else "eligible", created_at=base_start + timedelta(seconds=i * 60)))
        db.add(
            Payment(
                id=f"pay_base_{batch_tag}_{i}",
                order_id=oid,
                provider_payment_id=f"ppay_base_{batch_tag}_{i}",
                status="FAILED" if i % 12 == 0 else "CAPTURED",
                method="upi",
                segment_fields_json={"method": "upi", "vpa_handle": "oksbi", "error_source": "gateway" if i % 12 == 0 else None},
                error_code="GATEWAY_ERROR" if i % 12 == 0 else None,
                error_reason="transient_gateway_error" if i % 12 == 0 else None,
                provider_updated_at=ts_i,
            )
        )

    # 2. Generate 40 recent spike attempts over last 15 minutes (65% failure on oksbi)
    spike_start = now - timedelta(minutes=15)
    for i in range(40):
        ts_i = int((spike_start + timedelta(seconds=i * 22)).timestamp())
        oid = f"ord_spk_{batch_tag}_{i}"
        is_fail = i < 26
        db.add(Order(id=oid, provider_order_id=f"pord_spk_{batch_tag}_{i}", amount=110_000, currency="INR", status="unpaid" if is_fail else "paid", recovery_status="eligible" if is_fail else "completed", created_at=spike_start + timedelta(seconds=i * 22)))
        db.add(
            Payment(
                id=f"pay_spk_{batch_tag}_{i}",
                order_id=oid,
                provider_payment_id=f"ppay_spk_{batch_tag}_{i}",
                status="FAILED" if is_fail else "CAPTURED",
                method="upi",
                segment_fields_json={"method": "upi", "vpa_handle": "oksbi", "error_source": "bank" if is_fail else None},
                error_code="GATEWAY_ERROR" if is_fail else None,
                error_reason="bank_downtime" if is_fail else None,
                provider_updated_at=ts_i,
            )
        )
    db.commit()

    # 3. Seed two highlighted failed orders (standard + high-value) in the same spike
    created_refs = []
    for idx, (amt, ref) in enumerate([(125_000, f"demo_std_{batch_tag}"), (550_000, f"demo_hv_{batch_tag}")]):
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id=f"evt_{ref}",
            run_after=now,
            payload={
                "payment": {
                    "id": f"pay_{ref}",
                    "order_id": f"order_{ref}",
                    "reference_id": ref,
                    "amount": amt,
                    "currency": "INR",
                    "method": "upi",
                    "vpa": f"demo{idx}@oksbi",
                    "error_code": "GATEWAY_ERROR",
                    "error_reason": "bank_downtime",
                    "error_source": "bank",
                    "created_at": int(now.timestamp()),
                }
            },
        )
        created_refs.append(ref)
    drain_jobs(db, max_jobs=10, now=now)

    # 4. Run real statistical detector over DB payments
    det_res = run_incident_detector(db)
    inc_id = det_res["incident_ids"][0] if det_res["incident_ids"] else None
    if inc_id is None:
        existing_inc = db.scalar(select(Incident).where(Incident.status == "open").order_by(Incident.started_at.desc()))
        inc_id = existing_inc.id if existing_inc else None

    # 5. Run investigator and pass its validated diagnosis into policy execution
    diag_cause = None
    diag_uncertain = False
    if inc_id is not None:
        inv_res = investigate_incident(inc_id, db=db, agent=agent)
        inv_out = inv_res.get("output") or {}
        diag_cause = inv_out.get("cause")
        diag_uncertain = (
            bool(inv_out.get("human_review_required"))
            or bool(inv_out.get("contradictory_evidence_ids"))
            or (diag_cause == "unclear")
        )

    orders = db.scalars(select(Order).where(Order.reference_id.in_(created_refs))).all()
    action_ids = []
    for o in orders:
        act = execute_recovery_for_order(
            db,
            order_id=o.id,
            step=1,
            adapter=adapter,
            notifier=notifier,
            incident_id=inc_id,
            diagnosed_cause=diag_cause,
            diagnosis_uncertain=diag_uncertain,
            healthy_alternative_available=True,
            alternative_method="netbanking",
            now_utc=now,
        )
        action_ids.append(act.id)

    return {"incident_id": inc_id, "order_ids": [o.id for o in orders], "action_ids": action_ids}


@router.post("/api/incidents/detect", dependencies=[Depends(_require_admin)])
def run_incident_detector(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Run statistical + downtime incident detection over persisted payment attempts."""
    payments = db.scalars(select(Payment)).all()
    if not payments:
        return {"detected": 0, "incident_ids": []}

    samples = []
    for p in payments:
        seg = p.segment_fields_json or {}
        if p.provider_updated_at and p.provider_updated_at > 0:
            ts = datetime.fromtimestamp(int(p.provider_updated_at), tz=timezone.utc)
        else:
            ts = p.updated_at
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=timezone.utc)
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
    end_t = samples[-1].timestamp + timedelta(minutes=5)
    summary = detect_incidents(samples, [], start_t, end_t)

    existing_incidents = db.scalars(select(Incident)).all()
    created_ids = []
    for det in summary.incidents:
        # Deduplicate against existing incidents for the same segment & overlapping time window
        duplicate = False
        for ex in existing_incidents:
            if ex.segment_json != det.segment:
                continue
            ex_start = ex.started_at if ex.started_at.tzinfo else ex.started_at.replace(tzinfo=timezone.utc)
            ex_end = (
                (ex.resolved_at if ex.resolved_at.tzinfo else ex.resolved_at.replace(tzinfo=timezone.utc))
                if ex.resolved_at
                else None
            )
            if ex.status == "open" or (ex_end is not None and abs((ex_start - det.detected_at).total_seconds()) < 1800):
                duplicate = True
                break
        if duplicate:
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
    db.commit()
    return {"detected": len(created_ids), "incident_ids": created_ids}


@router.get("/api/incidents", dependencies=[Depends(_require_admin)])
def list_incidents(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    incs = db.scalars(select(Incident).order_by(Incident.started_at.desc())).all()
    return [
        {
            "id": i.id,
            "segment": i.segment_json,
            "started_at": i.started_at.isoformat(),
            "resolved_at": i.resolved_at.isoformat() if i.resolved_at else None,
            "status": i.status,
            "detector_version": i.detector_version,
            "evidence": i.evidence_json,
        }
        for i in incs
    ]


@router.get("/api/incidents/{incident_id}", dependencies=[Depends(_require_admin)])
def get_incident_detail(incident_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    payments = db.scalars(select(Payment)).all()
    matching_order_ids = {
        p.order_id
        for p in payments
        if (p.segment_fields_json or {}).get("method") == inc.segment_json.get("method")
        and (
            inc.segment_json.get("vpa_handle") is None
            or (p.segment_fields_json or {}).get("vpa_handle") == inc.segment_json.get("vpa_handle")
        )
    }
    orders = (
        db.scalars(select(Order).where(Order.id.in_(matching_order_ids))).all()
        if matching_order_ids
        else []
    )
    actions = db.scalars(select(Action).where(Action.incident_id == incident_id)).all()

    return {
        "incident": {
            "id": inc.id,
            "segment": inc.segment_json,
            "started_at": inc.started_at.isoformat(),
            "resolved_at": inc.resolved_at.isoformat() if inc.resolved_at else None,
            "status": inc.status,
            "detector_version": inc.detector_version,
            "evidence": inc.evidence_json,
        },
        "affected_orders": [
            {
                "id": o.id,
                "provider_order_id": o.provider_order_id,
                "amount": o.amount,
                "status": o.status,
                "recovery_status": o.recovery_status,
            }
            for o in orders
        ],
        "actions": [
            {
                "id": a.id,
                "order_id": a.order_id,
                "step": a.step,
                "status": a.status,
                "link_id": a.link_id,
                "decision_reason": a.decision_reason,
            }
            for a in actions
        ],
    }


@router.post("/api/incidents/{incident_id}/investigate", dependencies=[Depends(_require_admin)])
def investigate_incident(
    incident_id: str,
    db: Session = Depends(get_db),
    agent: InvestigatorAgent = Depends(get_investigator_agent),
) -> dict[str, Any]:
    inc = db.get(Incident, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    payments = db.scalars(select(Payment)).all()
    matching = [
        p
        for p in payments
        if (p.segment_fields_json or {}).get("method") == inc.segment_json.get("method")
        and (
            inc.segment_json.get("vpa_handle") is None
            or (p.segment_fields_json or {}).get("vpa_handle") == inc.segment_json.get("vpa_handle")
        )
    ]
    failed = [p for p in matching if p.status == "FAILED"]
    stats_ev = (inc.evidence_json or {}).get("stats") or {}

    inc_start = inc.started_at if inc.started_at.tzinfo else inc.started_at.replace(tzinfo=timezone.utc)
    baseline_rows = []
    window_rows = []
    for p in matching:
        if p.provider_updated_at and p.provider_updated_at > 0:
            p_ts = datetime.fromtimestamp(int(p.provider_updated_at), tz=timezone.utc)
        else:
            p_ts = p.updated_at if p.updated_at.tzinfo else p.updated_at.replace(tzinfo=timezone.utc)
        if p_ts < inc_start - timedelta(minutes=10):
            baseline_rows.append(p)
        else:
            window_rows.append(p)

    win_att = int(stats_ev.get("n_win") or stats_ev.get("attempts") or len(window_rows))
    win_fail = int(
        stats_ev.get("k_win")
        or stats_ev.get("failures")
        or sum(1 for p in window_rows if p.status == "FAILED")
    )
    base_att = int(stats_ev.get("n_base") or len(baseline_rows))
    base_fail = int(
        stats_ev.get("k_base")
        or sum(1 for p in baseline_rows if p.status == "FAILED")
    )
    window_failed = [p for p in window_rows if p.status == "FAILED"]

    bundle = IncidentEvidenceBundle(
        incident_id=inc.id,
        segment=inc.segment_json,
        window_start=inc.started_at,
        window_end=inc.resolved_at or datetime.now(timezone.utc),
        window_attempts=win_att,
        window_failures=win_fail,
        baseline_attempts=base_att,
        baseline_failures=base_fail,
        failure_records=[
            {
                "error_code": p.error_code,
                "error_reason": p.error_reason,
                "error_source": (p.segment_fields_json or {}).get("error_source"),
            }
            for p in window_failed
        ],
        downtimes=(
            [{"id": inc.id, **inc.segment_json, "status": inc.status}]
            if "provider_downtime" in (inc.evidence_json or {}).get("signal_types", [])
            else []
        ),
        recent_deploy_changes=[],
        affected_order_refs=[{"order_id": p.order_id, "status": p.status} for p in window_failed[:20]],
    )
    record = agent.investigate(bundle)

    evidence = dict(inc.evidence_json or {})
    evidence["investigation"] = record.model_dump(mode="json")
    inc.evidence_json = evidence

    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            actor="investigator",
            object_type="incident",
            object_id=inc.id,
            decision=record.output.cause.value,
            reason=f"Investigated via {record.classifier_mode} ({record.model_version})",
            model_version=record.model_version,
            details_json=record.model_dump(mode="json"),
        )
    )
    db.commit()
    return record.model_dump(mode="json")


@router.get("/api/orders/{order_id}/timeline", dependencies=[Depends(_require_admin)])
def get_order_timeline(order_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    payments = db.scalars(select(Payment).where(Payment.order_id == order_id)).all()
    actions = db.scalars(select(Action).where(Action.order_id == order_id)).all()
    payment_ids = [p.id for p in payments]
    action_ids = [a.id for a in actions]
    audits = db.scalars(
        select(AuditLog)
        .where(
            ((AuditLog.object_type == "order") & (AuditLog.object_id == order_id))
            | ((AuditLog.object_type == "payment") & (AuditLog.object_id.in_(payment_ids)))
            | ((AuditLog.object_type == "action") & (AuditLog.object_id.in_(action_ids)))
        )
        .order_by(AuditLog.time.asc())
    ).all()

    return {
        "order": {
            "id": order.id,
            "provider_order_id": order.provider_order_id,
            "reference_id": order.reference_id,
            "amount": order.amount,
            "currency": order.currency,
            "status": order.status,
            "recovery_status": order.recovery_status,
        },
        "payments": [
            {
                "id": p.id,
                "provider_payment_id": p.provider_payment_id,
                "status": p.status,
                "method": p.method,
                "segment_fields": p.segment_fields_json,
                "error_code": p.error_code,
                "error_reason": p.error_reason,
            }
            for p in payments
        ],
        "actions": [
            {
                "id": a.id,
                "step": a.step,
                "status": a.status,
                "link_id": a.link_id,
                "decision_reason": a.decision_reason,
            }
            for a in actions
        ],
        "audit_log": [
            {
                "id": log.id,
                "time": log.time.isoformat(),
                "actor": log.actor,
                "object_type": log.object_type,
                "object_id": log.object_id,
                "decision": log.decision,
                "reason": log.reason,
            }
            for log in audits
        ],
    }


@router.get("/api/recovery-actions", dependencies=[Depends(_require_admin)])
def list_recovery_actions(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    actions = db.scalars(select(Action).order_by(Action.created_at.desc())).all()
    return [
        {
            "id": a.id,
            "order_id": a.order_id,
            "incident_id": a.incident_id,
            "step": a.step,
            "idempotency_key": a.idempotency_key,
            "status": a.status,
            "link_id": a.link_id,
            "decision_reason": a.decision_reason,
            "created_at": a.created_at.isoformat(),
        }
        for a in actions
    ]


@router.post("/api/recovery-actions/{action_id}/approve", dependencies=[Depends(_require_admin)])
def approve_recovery_action(
    action_id: str,
    db: Session = Depends(get_db),
    adapter: PaymentLinkAdapter = Depends(get_payment_link_adapter),
    notifier: SimulatedNotificationSender = Depends(get_notifier),
    now_utc: datetime = Depends(get_now_utc),
) -> dict[str, Any]:
    action = db.get(Action, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.status != "pending_approval":
        raise HTTPException(status_code=400, detail=f"Action status is '{action.status}', not pending_approval")

    diag_cause = None
    diag_uncertain = False
    if action.incident_id:
        inc = db.get(Incident, action.incident_id)
        if inc is not None:
            inv_out = ((inc.evidence_json or {}).get("investigation") or {}).get("output") or {}
            diag_cause = inv_out.get("cause")
            diag_uncertain = (
                bool(inv_out.get("human_review_required"))
                or bool(inv_out.get("contradictory_evidence_ids"))
                or (diag_cause == "unclear")
            )

    offer_alt = "alternative" in (action.decision_reason or "").lower()
    updated = execute_recovery_for_order(
        db,
        order_id=action.order_id,
        step=action.step,
        adapter=adapter,
        notifier=notifier,
        approved_by_merchant=True,
        incident_id=action.incident_id,
        diagnosed_cause=diag_cause,
        diagnosis_uncertain=diag_uncertain,
        healthy_alternative_available=offer_alt,
        alternative_method="netbanking" if offer_alt else None,
        now_utc=now_utc,
    )
    return {"id": updated.id, "status": updated.status, "link_id": updated.link_id, "decision_reason": updated.decision_reason}


@router.post("/api/recovery-actions/{action_id}/reject", dependencies=[Depends(_require_admin)])
def reject_recovery_action(action_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    action = db.get(Action, action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Action not found")
    if action.status != "pending_approval":
        raise HTTPException(
            status_code=400,
            detail=f"Action status is '{action.status}'; only pending_approval actions can be rejected",
        )
    action.status = "rejected"
    db.add(
        AuditLog(
            id=f"aud_{uuid.uuid4().hex[:16]}",
            actor="merchant_admin",
            object_type="action",
            object_id=action.id,
            decision="action_rejected",
            reason="Rejected by merchant operator",
        )
    )
    db.commit()
    return {"id": action.id, "status": action.status}


@router.post("/api/recovery/kill-switch", dependencies=[Depends(_require_admin)])
def toggle_kill_switch(body: KillSwitchRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    set_kill_switch(db, body.enabled)
    return {"kill_switch_enabled": body.enabled}


@router.get("/api/audit-log", dependencies=[Depends(_require_admin)])
def list_audit_log(limit: int = 100, db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    logs = db.scalars(select(AuditLog).order_by(AuditLog.time.desc()).limit(min(limit, 250))).all()
    return [
        {
            "id": log.id,
            "time": log.time.isoformat(),
            "actor": log.actor,
            "object_type": log.object_type,
            "object_id": log.object_id,
            "decision": log.decision,
            "reason": log.reason,
            "model_version": log.model_version,
            "policy_version": log.policy_version,
        }
        for log in logs
    ]


@router.get("/api/metrics", dependencies=[Depends(_require_admin)])
def get_metrics(db: Session = Depends(get_db)) -> dict[str, Any]:
    return compute_dashboard_metrics(db)
