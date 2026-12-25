"""Tests for plain-English 'why' explanations and One-Order Story View."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.api.routes import get_notifier, get_payment_link_adapter
from backend.app.config import Settings, get_settings
from backend.app.db.models import Action, AuditLog, Incident, Job, Order
from backend.app.db.session import create_db_engine, create_session_factory, get_db, init_db
from backend.app.ingestion.service import ingest_event
from backend.app.main import app
from backend.app.recovery.explain import explain_action_plain_text
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import SimulatedPaymentLinkAdapter
from backend.app.worker.runner import drain_jobs


def test_explain_action_plain_text_covers_all_cases() -> None:
    inc = Incident(
        id="inc_exp_1",
        segment_json={"method": "upi", "vpa_handle": "oksbi"},
        started_at=datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc),
        status="open",
        detector_version="det_v1.0.0",
        evidence_json={},
    )
    job_11_ist = Job(
        id="job_1",
        job_type="schedule_recovery",
        payload_json={"order_id": "ord_1", "step": 1},
        status="pending",
        run_after=datetime(2026, 1, 1, 5, 30, tzinfo=timezone.utc),  # 11:00 IST
    )
    job_09_ist = Job(
        id="job_2",
        job_type="schedule_recovery",
        payload_json={"order_id": "ord_1", "step": 1},
        status="pending",
        run_after=datetime(2026, 1, 2, 3, 30, tzinfo=timezone.utc),  # 09:00 IST
    )

    # 1. Incident hold (with and without job)
    a_hold = Action(
        id="act_1", order_id="ord_1", incident_id="inc_exp_1", step=1,
        idempotency_key="k1", status="held",
        decision_reason="Active incident and no healthy alternative known; hold nudge until resolution",
    )
    assert explain_action_plain_text(a_hold, inc, job_11_ist) == "Held: UPI downtime on oksbi. Next check at 11:00 IST."
    assert explain_action_plain_text(a_hold, inc, None) == "Held: UPI downtime on oksbi."

    # 2. Quiet hours (with and without job)
    a_quiet = Action(
        id="act_2", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k2", status="held",
        decision_reason="Quiet hours in merchant timezone; defer until permitted window",
    )
    assert explain_action_plain_text(a_quiet, None, job_09_ist) == "Waiting: no messages from 21:00 to 09:00. Will retry at 09:00 IST."
    assert explain_action_plain_text(a_quiet, None, None) == "Waiting: no messages from 21:00 to 09:00."

    # 3. Needs approval (high-value & uncertain)
    a_hv = Action(
        id="act_3", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k3", status="pending_approval",
        decision_reason="No active incident and order eligible; offer Standard Payment Link",
    )
    assert explain_action_plain_text(a_hv, None, None) == "Waiting for you: high-value order."

    # 4. Max hold passed
    a_max = Action(
        id="act_4", order_id="ord_1", incident_id="inc_exp_1", step=1,
        idempotency_key="k4", status="pending_approval",
        decision_reason="Active incident hold exceeded 6.0h max hold; escalate to merchant review",
    )
    assert explain_action_plain_text(a_max, inc, None) == "Needs review: held for over 6 hours."

    # 5. Already paid
    a_paid = Action(
        id="act_5", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k5", status="blocked",
        decision_reason="Order already paid; recovery complete",
    )
    assert explain_action_plain_text(a_paid, None, None) == "Stopped: order is paid."

    # 6. Limit or 48h window
    a_lim = Action(
        id="act_6", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k6", status="blocked",
        decision_reason="Contact limit reached within 48h; exhausted",
    )
    a_win = Action(
        id="act_6b", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k6b", status="blocked",
        decision_reason="48h recovery window expired; exhausted",
    )
    assert explain_action_plain_text(a_lim, None, None) == "Stopped: message limit or 48-hour window reached."
    assert explain_action_plain_text(a_win, None, None) == "Stopped: message limit or 48-hour window reached."

    # 7. No consent / opted out
    a_opt = Action(
        id="act_7", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k7", status="blocked",
        decision_reason="Customer opted out or missing consent; no contact",
    )
    assert explain_action_plain_text(a_opt, None, None) == "Stopped: customer has not consented or has opted out."

    # 8. Kill switch & Sent
    a_ks = Action(
        id="act_8", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k8", status="blocked",
        decision_reason="Global kill switch enabled; execution paused",
    )
    a_sent = Action(
        id="act_9", order_id="ord_1", incident_id=None, step=1,
        idempotency_key="k9", status="sent",
        decision_reason="Incident resolved and order eligible; offer Standard Payment Link",
    )
    assert explain_action_plain_text(a_ks, None, None) == "Stopped: global kill switch is enabled."
    assert explain_action_plain_text(a_sent, None, None) == "Sent: Payment Link sent (simulated message)."


@pytest.fixture()
def story_ctx(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'story.db'}"
    engine = create_db_engine(db_url)
    init_db(engine)
    SessionFactory = create_session_factory(engine)
    settings = Settings(
        app_env="development",
        database_url=db_url,
        razorpay_webhook_secret="whsec_story",
        simulator_api_key="sim_story",
        admin_api_key="admin_story",
        recovery_delay_seconds=5,
    )
    sim_adapter = SimulatedPaymentLinkAdapter()
    sim_notifier = SimulatedNotificationSender()

    def override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_payment_link_adapter] = lambda: sim_adapter
    app.dependency_overrides[get_notifier] = lambda: sim_notifier
    client = TestClient(app)
    yield client, SessionFactory, settings, sim_adapter, sim_notifier
    app.dependency_overrides.clear()
    engine.dispose()


def test_one_order_story_end_to_end_sequence(story_ctx) -> None:
    """Story view reads Failed -> Incident -> Held -> Resolved -> Sent -> Paid in time order."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = story_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    t_fail = datetime(2026, 1, 1, 5, 0, tzinfo=timezone.utc)    # 10:30 IST
    t_res = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)     # 11:30 IST
    t_send = datetime(2026, 1, 1, 6, 5, tzinfo=timezone.utc)    # 11:35 IST
    t_paid = datetime(2026, 1, 1, 6, 10, tzinfo=timezone.utc)   # 11:40 IST

    with SessionFactory() as db:
        # 1. Downtime started at 10:30 IST
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.downtime.started",
            provider_event_id="evt_st_dt_1",
            run_after=t_fail,
            payload={
                "event": "payment.downtime.started",
                "created_at": int(t_fail.timestamp()),
                "payload": {
                    "payment.downtime": {
                        "entity": {
                            "id": "down_st_01",
                            "entity": "payment.downtime",
                            "method": "upi",
                            "begin": int(t_fail.timestamp()),
                            "end": None,
                            "status": "started",
                            "instrument": {"vpa_handle": "oksbi"},
                        }
                    }
                },
            },
        )
        # 2. Failed ₹1,000 UPI payment on oksbi at 10:30 IST
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id="evt_st_fail_1",
            run_after=t_fail,
            payload={
                "payment": {
                    "id": "pay_st_fail_1",
                    "order_id": "order_st_1",
                    "amount": 100_000,
                    "currency": "INR",
                    "method": "upi",
                    "vpa": "buyer@oksbi",
                    "created_at": int(t_fail.timestamp()),
                }
            },
        )
        drain_jobs(db, now=t_fail, adapter=sim_adapter, notifier=sim_notifier)
        # Held at 10:30:10 IST
        drain_jobs(db, now=t_fail + timedelta(seconds=10), adapter=sim_adapter, notifier=sim_notifier)

        order = db.scalar(select(Order).where(Order.provider_order_id == "order_st_1"))
        order_id = order.id

        # Check plain_why on /api/recovery-actions while held
        acts = client.get("/api/recovery-actions", headers=admin_hdr).json()
        assert len(acts) == 1
        assert acts[0]["plain_why"].startswith("Held: UPI downtime on oksbi. Next check at ")

        # 3. Downtime resolves at 11:30 IST
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.downtime.resolved",
            provider_event_id="evt_st_dt_2",
            run_after=t_res,
            payload={
                "event": "payment.downtime.resolved",
                "created_at": int(t_res.timestamp()),
                "payload": {
                    "payment.downtime": {
                        "entity": {
                            "id": "down_st_01",
                            "entity": "payment.downtime",
                            "method": "upi",
                            "begin": int(t_fail.timestamp()),
                            "end": int(t_res.timestamp()),
                            "status": "resolved",
                            "instrument": {"vpa_handle": "oksbi"},
                        }
                    }
                },
            },
        )
        drain_jobs(db, now=t_res, adapter=sim_adapter, notifier=sim_notifier)

        # 4. Worker sends Payment Link at 11:35 IST
        drain_jobs(db, now=t_send, adapter=sim_adapter, notifier=sim_notifier)
        act = db.scalar(select(Action).where(Action.order_id == order_id))
        assert act.status == "sent"
        link_suffix = act.link_id.replace("plink_", "")

        # 5. Customer pays link at 11:40 IST
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.captured",
            provider_event_id="evt_st_paid_1",
            run_after=t_paid,
            payload={
                "event": "payment.captured",
                "created_at": int(t_paid.timestamp()),
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_st_paid_1",
                            "order_id": "order_st_link_99",
                            "amount": 100_000,
                            "currency": "INR",
                            "method": "netbanking",
                            "bank": "CNRB",
                            "description": f"#{link_suffix}",
                            "created_at": int(t_paid.timestamp()),
                        }
                    }
                },
            },
        )
        drain_jobs(db, now=t_paid, adapter=sim_adapter, notifier=sim_notifier)

    tl = client.get(f"/api/orders/{order_id}/timeline", headers=admin_hdr).json()
    labels = [s["label"] for s in tl["story"]]
    assert labels == ["Failed", "Incident", "Held", "Resolved", "Sent", "Paid"]
    assert tl["story"][0]["summary"] == "UPI payment of ₹1,000 failed on oksbi."
    assert tl["story"][0]["time_ist"] == "10:30 IST"
    assert tl["story"][0]["origin"] == "simulated"
    assert tl["story"][1]["origin"] == "real_test_mode"
    assert tl["story"][5]["origin"] == "real_test_mode"
    assert "original order closed" in tl["story"][5]["summary"].lower()
