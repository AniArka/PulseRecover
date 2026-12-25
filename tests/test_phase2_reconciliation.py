"""Phase 2 correctness tests: deduplication, out-of-order replay, and security boundaries."""

from __future__ import annotations

import hashlib
import hmac
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.config import Settings, get_settings
from backend.app.db.models import AuditLog, Event, Job, Order, Payment
from backend.app.db.session import create_db_engine, create_session_factory, get_db, init_db
from backend.app.main import app
from backend.app.worker.runner import drain_jobs


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def _razorpay_payment_payload(
    *,
    event: str,
    payment_id: str,
    order_id: str,
    created_at: int,
    method: str = "upi",
    vpa: str | None = "alice@oksbi",
    bank: str | None = None,
    error_code: str | None = None,
) -> bytes:
    entity = {
        "id": payment_id,
        "order_id": order_id,
        "amount": 10000,
        "currency": "INR",
        "method": method,
        "created_at": created_at,
    }
    if vpa is not None:
        entity["vpa"] = vpa
    if bank is not None:
        entity["bank"] = bank
    if error_code is not None:
        entity["error_code"] = error_code

    return json.dumps(
        {
            "event": event,
            "created_at": created_at,
            "payload": {"payment": {"entity": entity}},
        }
    ).encode("utf-8")


@pytest.fixture()
def test_ctx(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'test.db'}"
    engine = create_db_engine(db_url)
    init_db(engine)
    SessionFactory = create_session_factory(engine)
    settings = Settings(
        app_env="development",
        database_url=db_url,
        razorpay_webhook_secret="whsec_test_secret",
        simulator_api_key="sim_secret",
        admin_api_key="admin_secret",
    )

    def override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    yield client, SessionFactory, settings
    app.dependency_overrides.clear()
    engine.dispose()


def test_duplicate_webhook_five_times_creates_single_event_and_job(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx
    body = _razorpay_payment_payload(
        event="payment.failed",
        payment_id="pay_dup_001",
        order_id="order_dup_001",
        created_at=1700000100,
        error_code="GATEWAY_ERROR",
    )
    sig = _sign(body, settings.razorpay_webhook_secret)

    for i in range(5):
        resp = client.post(
            "/webhooks/razorpay",
            content=body,
            headers={
                "X-Razorpay-Signature": sig,
                "X-Razorpay-Event-Id": "evt_dup_001",
            },
        )
        assert resp.status_code == 200
        assert resp.json()["duplicate"] is (i > 0)

    with SessionFactory() as db:
        assert db.scalar(select(func.count(Event.id))) == 1
        assert db.scalar(select(func.count(Job.id))) == 1
        processed = drain_jobs(db)
        assert processed == 1
        assert db.scalar(select(func.count(Order.id))) == 1
        assert db.scalar(select(func.count(Payment.id))) == 1


def test_captured_before_older_failed_keeps_order_paid(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx

    captured_body = _razorpay_payment_payload(
        event="payment.captured",
        payment_id="pay_ooo_001",
        order_id="order_ooo_001",
        created_at=1700000200,
    )
    failed_body = _razorpay_payment_payload(
        event="payment.failed",
        payment_id="pay_ooo_001",
        order_id="order_ooo_001",
        created_at=1700000100,
        error_code="BAD_REQUEST_ERROR",
    )

    r1 = client.post(
        "/webhooks/razorpay",
        content=captured_body,
        headers={
            "X-Razorpay-Signature": _sign(captured_body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_ooo_cap",
        },
    )
    r2 = client.post(
        "/webhooks/razorpay",
        content=failed_body,
        headers={
            "X-Razorpay-Signature": _sign(failed_body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_ooo_fail",
        },
    )
    assert r1.status_code == 200 and r2.status_code == 200

    with SessionFactory() as db:
        assert drain_jobs(db) == 2
        order = db.scalar(select(Order).where(Order.provider_order_id == "order_ooo_001"))
        payment = db.scalar(select(Payment).where(Payment.provider_payment_id == "pay_ooo_001"))
        assert order is not None and payment is not None
        assert order.status == "paid"
        assert order.recovery_status == "completed"
        assert payment.status == "CAPTURED"
        audits = db.scalars(
            select(AuditLog).where(AuditLog.decision == "block_regression")
        ).all()
        assert len(audits) == 1


def test_failed_then_later_success_reconciles_and_completes_recovery(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx

    fail_body = _razorpay_payment_payload(
        event="payment.failed",
        payment_id="pay_rec_001",
        order_id="order_rec_001",
        created_at=1700000100,
        error_code="SERVER_ERROR",
    )
    cap_body = _razorpay_payment_payload(
        event="payment.captured",
        payment_id="pay_rec_002",
        order_id="order_rec_001",
        created_at=1700000300,
        method="netbanking",
        vpa=None,
        bank="CNRB",
    )

    for eid, body in [("evt_rec_1", fail_body), ("evt_rec_2", cap_body)]:
        resp = client.post(
            "/webhooks/razorpay",
            content=body,
            headers={
                "X-Razorpay-Signature": _sign(body, settings.razorpay_webhook_secret),
                "X-Razorpay-Event-Id": eid,
            },
        )
        assert resp.status_code == 200

    with SessionFactory() as db:
        assert drain_jobs(db) == 2
        order = db.scalar(select(Order).where(Order.provider_order_id == "order_rec_001"))
        assert order is not None
        assert order.status == "paid"
        assert order.recovery_status == "completed"

        p1 = db.scalar(select(Payment).where(Payment.provider_payment_id == "pay_rec_001"))
        assert p1 is not None
        assert p1.segment_fields_json.get("vpa_handle") == "oksbi"


def test_missing_bank_and_vpa_does_not_invent_segment(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx
    body = _razorpay_payment_payload(
        event="payment.failed",
        payment_id="pay_min_001",
        order_id="order_min_001",
        created_at=1700000500,
        method="upi",
        vpa=None,
        bank=None,
        error_code="GATEWAY_ERROR",
    )
    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": _sign(body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_min_001",
        },
    )
    assert resp.status_code == 200

    with SessionFactory() as db:
        drain_jobs(db)
        p = db.scalar(select(Payment).where(Payment.provider_payment_id == "pay_min_001"))
        assert p is not None
        assert p.segment_fields_json == {"method": "upi"}


def test_conflicting_cancelled_then_captured_marks_ambiguous(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx
    cancel_body = _razorpay_payment_payload(
        event="payment.cancelled",
        payment_id="pay_amb_001",
        order_id="order_amb_001",
        created_at=1700000100,
    )
    cap_body = _razorpay_payment_payload(
        event="payment.captured",
        payment_id="pay_amb_001",
        order_id="order_amb_001",
        created_at=1700000200,
    )
    for eid, body in [("evt_amb_1", cancel_body), ("evt_amb_2", cap_body)]:
        client.post(
            "/webhooks/razorpay",
            content=body,
            headers={
                "X-Razorpay-Signature": _sign(body, settings.razorpay_webhook_secret),
                "X-Razorpay-Event-Id": eid,
            },
        )

    with SessionFactory() as db:
        drain_jobs(db)
        order = db.scalar(select(Order).where(Order.provider_order_id == "order_amb_001"))
        payment = db.scalar(select(Payment).where(Payment.provider_payment_id == "pay_amb_001"))
        assert order is not None and payment is not None
        assert order.status == "ambiguous"
        assert order.recovery_status == "paused"
        assert payment.status == "NEEDS_RECONCILIATION"


def test_simulator_rejected_outside_dev_and_timeline_requires_auth(test_ctx) -> None:
    client, SessionFactory, settings = test_ctx

    # Unauthenticated timeline request
    resp_unauth = client.get("/api/orders/ord_missing/timeline")
    assert resp_unauth.status_code == 401

    # Health endpoints
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 200

    # Simulator endpoint rejected in production
    prod_settings = Settings(
        app_env="production",
        database_url=settings.database_url,
        razorpay_webhook_secret=settings.razorpay_webhook_secret,
        simulator_api_key=settings.simulator_api_key,
        admin_api_key=settings.admin_api_key,
    )
    app.dependency_overrides[get_settings] = lambda: prod_settings
    resp_prod = client.post(
        "/dev/simulator/events",
        json={"event_type": "payment.failed", "payload": {}},
        headers={"X-Simulator-Key": settings.simulator_api_key},
    )
    assert resp_prod.status_code == 403
