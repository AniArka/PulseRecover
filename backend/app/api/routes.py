"""FastAPI routes for webhooks, simulator ingestion, timelines, and health checks."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import Action, AuditLog, Order, Payment
from backend.app.db.session import get_db
from backend.app.ingestion.service import ingest_event
from backend.app.ingestion.signature import verify_razorpay_signature

router = APIRouter()


class SimulatorEventRequest(BaseModel):
    event_type: str = Field(..., examples=["payment.failed", "payment.captured"])
    provider_event_id: str | None = None
    payload: dict[str, Any]


def _require_admin(
    x_admin_key: str | None = Header(default=None),
    settings: Settings = Depends(get_settings),
) -> None:
    if not x_admin_key or x_admin_key != settings.admin_api_key:
        raise HTTPException(status_code=401, detail="Unauthorized")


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


@router.post("/dev/simulator/events")
def receive_simulator_event(
    body: SimulatorEventRequest,
    x_simulator_key: str | None = Header(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    if not settings.is_dev:
        raise HTTPException(status_code=403, detail="Simulator endpoints are disabled outside development")
    if not x_simulator_key or x_simulator_key != settings.simulator_api_key:
        raise HTTPException(status_code=401, detail="Unauthorized simulator request")

    res = ingest_event(
        db,
        source="simulator",
        event_type=body.event_type,
        payload=body.payload,
        provider_event_id=body.provider_event_id,
    )
    return {"accepted": True, "source": "simulator", "event_id": res.event_id, "duplicate": res.duplicate}


@router.get("/api/orders/{order_id}/timeline", dependencies=[Depends(_require_admin)])
def get_order_timeline(order_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    order = db.get(Order, order_id)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found")

    payments = db.scalars(select(Payment).where(Payment.order_id == order_id)).all()
    actions = db.scalars(select(Action).where(Action.order_id == order_id)).all()
    payment_ids = [p.id for p in payments]
    audits = db.scalars(
        select(AuditLog)
        .where(
            ((AuditLog.object_type == "order") & (AuditLog.object_id == order_id))
            | ((AuditLog.object_type == "payment") & (AuditLog.object_id.in_(payment_ids)))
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
