"""Regression tests for Bugs 1-4 and smaller product/security fixes."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from backend.app.api.routes import get_notifier, get_now_utc, get_payment_link_adapter
from backend.app.attribution.service import compute_dashboard_metrics
from backend.app.config import Settings, get_settings
from backend.app.db.models import Action, Event, Incident, Job, Order, Payment
from backend.app.db.session import create_db_engine, create_session_factory, get_db, init_db
from backend.app.ingestion.service import ingest_event
from backend.app.main import app
from backend.app.recovery.executor import execute_recovery_for_order
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import SimulatedPaymentLinkAdapter
from backend.app.worker.runner import drain_jobs, run_worker_loop


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.fixture()
def bug_ctx(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'bugs.db'}"
    engine = create_db_engine(db_url)
    init_db(engine)
    SessionFactory = create_session_factory(engine)
    settings = Settings(
        app_env="development",
        database_url=db_url,
        razorpay_webhook_secret="whsec_bug_test",
        simulator_api_key="sim_bug_test",
        admin_api_key="admin_bug_test",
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


def test_bug2_paid_recovery_link_closes_original_order(bug_ctx) -> None:
    """Bug 2: payment_link.paid / payment.captured with <order_id>_s1 closes original order."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)

    with SessionFactory() as db:
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_orig_fail_1",
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_orig_fail_1",
                            "order_id": "order_orig_001",
                            "amount": 150000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "buyer@oksbi",
                            "error_code": "GATEWAY_ERROR",
                            "created_at": int(daytime.timestamp()),
                        }
                    }
                }
            },
        )
        drain_jobs(db)
        orig_order = db.scalar(select(Order).where(Order.provider_order_id == "order_orig_001"))
        assert orig_order is not None

        action = execute_recovery_for_order(
            db,
            order_id=orig_order.id,
            step=1,
            adapter=sim_adapter,
            notifier=sim_notifier,
            now_utc=daytime,
        )
        assert action.status == "sent"
        assert action.link_id is not None
        link_suffix = action.link_id.replace("plink_", "")

    # Now simulate Razorpay sending payment.captured for the NEW link order_id + description="#<link_suffix>"
    cap_body = json.dumps(
        {
            "event": "payment.captured",
            "created_at": 1700000600,
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_via_link_001",
                        "order_id": "order_razorpay_new_link_999",
                        "amount": 150000,
                        "currency": "INR",
                        "method": "netbanking",
                        "bank": "CNRB",
                        "description": f"#{link_suffix}",
                        "created_at": 1700000600,
                    }
                }
            },
        }
    ).encode("utf-8")

    resp = client.post(
        "/webhooks/razorpay",
        content=cap_body,
        headers={
            "X-Razorpay-Signature": _sign(cap_body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_link_captured_001",
        },
    )
    assert resp.status_code == 200

    with SessionFactory() as db:
        drain_jobs(db)
        # No second order was created!
        assert db.scalar(select(func.count(Order.id))) == 1
        refreshed = db.get(Order, orig_order.id)
        assert refreshed.status == "paid"
        assert refreshed.recovery_status == "completed"
        metrics = compute_dashboard_metrics(db)
        assert metrics["live"]["recovered_orders"] == 1
        assert metrics["live"]["recovered_gmv_inr"] == 1500.0


def test_bug1_background_worker_loop_processes_webhook_jobs(bug_ctx) -> None:
    """Bug 1: background worker loop automatically claims and processes queued webhook jobs."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx

    body = json.dumps(
        {
            "event": "payment.failed",
            "created_at": 1700000100,
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_bg_001",
                        "order_id": "order_bg_001",
                        "amount": 80000,
                        "currency": "INR",
                        "method": "upi",
                        "created_at": 1700000100,
                    }
                }
            },
        }
    ).encode("utf-8")

    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": _sign(body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_bg_001",
        },
    )
    assert resp.status_code == 200

    async def _run_briefly():
        stop_event = asyncio.Event()
        task = asyncio.create_task(
            run_worker_loop(
                SessionFactory,
                stop_event,
                poll_interval_seconds=0.05,
                adapter=sim_adapter,
                notifier=sim_notifier,
            )
        )
        await asyncio.sleep(0.25)
        stop_event.set()
        await task

    asyncio.run(_run_briefly())

    with SessionFactory() as db:
        evt = db.scalar(select(Event).where(Event.provider_event_id == "evt_bg_001"))
        assert evt is not None and evt.processed_at is not None
        order = db.scalar(select(Order).where(Order.provider_order_id == "order_bg_001"))
        assert order is not None and order.status == "unpaid"


def test_bug3_approval_respects_quiet_hours_and_48h_window(bug_ctx) -> None:
    """Bug 3: approve endpoint uses injected/real time and obeys quiet hours & 48h expiry."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)   # 11:30 IST
    quiet_night = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)  # 23:30 IST
    expired_time = daytime + timedelta(hours=49)

    with SessionFactory() as db:
        order = Order(
            id="ord_hv_quiet",
            provider_order_id="order_ext_hv_quiet",
            amount=550_000,
            currency="INR",
            status="unpaid",
            recovery_status="eligible",
            created_at=daytime,
        )
        db.add(order)
        db.flush()
        act = execute_recovery_for_order(
            db,
            order_id=order.id,
            step=1,
            adapter=sim_adapter,
            notifier=sim_notifier,
            now_utc=daytime,
        )
        assert act.status == "pending_approval"
        act_id = act.id

    # 1. Approve during quiet hours -> held (deferred), NOT sent!
    app.dependency_overrides[get_now_utc] = lambda: quiet_night
    r_quiet = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_quiet.status_code == 200
    assert r_quiet.json()["status"] == "held"

    # Reset back to pending_approval and test >48h window expiry -> blocked!
    with SessionFactory() as db:
        a = db.get(Action, act_id)
        a.status = "pending_approval"
        db.commit()

    app.dependency_overrides[get_now_utc] = lambda: expired_time
    r_exp = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_exp.status_code == 200
    assert r_exp.json()["status"] == "blocked"


def test_bug4_failed_payment_automatically_schedules_and_executes_recovery(bug_ctx) -> None:
    """Bug 4: failed payment automatically queues schedule_recovery and executes link send."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)

    with SessionFactory() as db:
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_auto_rec_1",
            run_after=daytime,
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_auto_rec_1",
                            "order_id": "order_auto_rec_1",
                            "amount": 90_000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "user@ybl",
                            "error_code": "GATEWAY_ERROR",
                            "created_at": int(daytime.timestamp()),
                        }
                    }
                }
            },
        )
        # Step 1: process_event runs and schedules `schedule_recovery` job after delay
        processed_1 = drain_jobs(db, now=daytime, adapter=sim_adapter, notifier=sim_notifier)
        assert processed_1 == 1
        sched_job = db.scalar(select(Job).where(Job.job_type == "schedule_recovery"))
        assert sched_job is not None and sched_job.status == "pending"

        # Step 2: once delay passes, worker executes recovery automatically
        future = daytime + timedelta(seconds=10)
        processed_2 = drain_jobs(db, now=future, adapter=sim_adapter, notifier=sim_notifier)
        assert processed_2 == 1

        act = db.scalar(select(Action))
        assert act is not None and act.status == "sent"
        assert act.link_id is not None
        assert len(sim_notifier.sent) == 1


def test_smaller_fixes_detect_dedup_reject_sent_and_prod_keys(bug_ctx) -> None:
    """Covers duplicate detect prevention, reject on sent action, and prod default key refusal."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)

    # 1. Prod refuses built-in default keys
    with pytest.raises(RuntimeError):
        Settings(app_env="production", admin_api_key="dev-admin-key").validate_startup()
    with pytest.raises(RuntimeError):
        Settings(app_env="production", admin_api_key="strong-prod-key", simulator_api_key="dev-simulator-key").validate_startup()

    # 2. Reject on already-sent action returns 400
    with SessionFactory() as db:
        order = Order(
            id="ord_rej_sent",
            provider_order_id="order_ext_rej_sent",
            amount=50_000,
            currency="INR",
            status="unpaid",
            recovery_status="eligible",
            created_at=daytime,
        )
        db.add(order)
        db.flush()
        act = execute_recovery_for_order(
            db,
            order_id=order.id,
            step=1,
            adapter=sim_adapter,
            notifier=sim_notifier,
            now_utc=daytime,
        )
        assert act.status == "sent"
        act_id = act.id

    r_rej = client.post(f"/api/recovery-actions/{act_id}/reject", headers=admin_hdr)
    assert r_rej.status_code == 400

    # 3. Repeated /api/incidents/detect calls do not duplicate incidents and use provider_updated_at
    with SessionFactory() as db:
        base_ts = int(datetime(2026, 1, 2, 10, 0, tzinfo=timezone.utc).timestamp())
        # 2 hours of baseline (120 attempts @ 8% failure)
        for i in range(120):
            ts = base_ts + i * 60
            db.add(Order(id=f"ord_b_{i}", provider_order_id=f"pord_b_{i}", amount=50000, currency="INR"))
            db.add(
                Payment(
                    id=f"pay_b_{i}",
                    order_id=f"ord_b_{i}",
                    provider_payment_id=f"ppay_b_{i}",
                    status="FAILED" if i % 12 == 0 else "CAPTURED",
                    method="upi",
                    segment_fields_json={"method": "upi", "vpa_handle": "oksbi"},
                    provider_updated_at=ts,
                )
            )
        # 20m spike (60 attempts @ 70% failure, 20s spacing -> 30 attempts per 10m window)
        spike_ts = base_ts + 7200
        for i in range(60):
            ts = spike_ts + i * 20
            db.add(Order(id=f"ord_s_{i}", provider_order_id=f"pord_s_{i}", amount=50000, currency="INR"))
            db.add(
                Payment(
                    id=f"pay_s_{i}",
                    order_id=f"ord_s_{i}",
                    provider_payment_id=f"ppay_s_{i}",
                    status="FAILED" if i < 42 else "CAPTURED",
                    method="upi",
                    segment_fields_json={"method": "upi", "vpa_handle": "oksbi"},
                    provider_updated_at=ts,
                )
            )
        db.commit()

    r_det1 = client.post("/api/incidents/detect", headers=admin_hdr)
    r_det2 = client.post("/api/incidents/detect", headers=admin_hdr)
    assert r_det1.status_code == 200 and r_det1.json()["detected"] == 1
    assert r_det2.status_code == 200 and r_det2.json()["detected"] == 0


def test_credibility6_and_7_real_baseline_and_diagnosis_drives_policy(bug_ctx) -> None:
    """Credibility 6 & 7: /investigate uses real DB baseline, and diagnosis alters policy choice."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)

    # Create an incident with NO stats snapshot, plus 50 actual DB baseline payments (5 failed)
    with SessionFactory() as db:
        inc_start = daytime - timedelta(minutes=10)
        inc = Incident(
            id="inc_real_base_01",
            segment_json={"method": "upi", "vpa_handle": "ybl"},
            started_at=inc_start,
            status="open",
            detector_version="det_v1.0.0",
            evidence_json={"signal_types": ["merchant_anomaly"]},
        )
        db.add(inc)
        for i in range(50):
            ts = int((inc_start - timedelta(minutes=60) + timedelta(seconds=i * 30)).timestamp())
            db.add(Order(id=f"ord_rb_{i}", provider_order_id=f"pord_rb_{i}", amount=50000, currency="INR"))
            db.add(
                Payment(
                    id=f"pay_rb_{i}",
                    order_id=f"ord_rb_{i}",
                    provider_payment_id=f"ppay_rb_{i}",
                    status="FAILED" if i < 5 else "CAPTURED",
                    method="upi",
                    segment_fields_json={"method": "upi", "vpa_handle": "ybl"},
                    provider_updated_at=ts,
                )
            )
        # Current window failures
        for i in range(25):
            ts = int((inc_start + timedelta(seconds=i * 20)).timestamp())
            db.add(Order(id=f"ord_rw_{i}", provider_order_id=f"pord_rw_{i}", amount=50000, currency="INR"))
            db.add(
                Payment(
                    id=f"pay_rw_{i}",
                    order_id=f"ord_rw_{i}",
                    provider_payment_id=f"ppay_rw_{i}",
                    status="FAILED" if i < 15 else "CAPTURED",
                    method="upi",
                    segment_fields_json={"method": "upi", "vpa_handle": "ybl"},
                    error_reason="merchant_config_invalid" if i < 15 else None,
                    provider_updated_at=ts,
                )
            )
        db.commit()

    inv_resp = client.post("/api/incidents/inc_real_base_01/investigate", headers=admin_hdr)
    assert inv_resp.status_code == 200
    assert inv_resp.json()["output"]["cause"] == "merchant_integration_error"

    # Now verify an ordinary failed ybl order (with NO error_source='merchant' on the payment itself)
    # is held by Priority 7 ALERT_MERCHANT_HOLD because the incident diagnosis says merchant_integration_error!
    with SessionFactory() as db:
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_diag_drives_1",
            run_after=daytime,
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_diag_drives_1",
                            "order_id": "order_diag_drives_1",
                            "amount": 75_000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "buyer@ybl",
                            "error_code": "BAD_REQUEST_ERROR",
                            "created_at": int(daytime.timestamp()),
                        }
                    }
                }
            },
        )
        drain_jobs(db, now=daytime, adapter=sim_adapter, notifier=sim_notifier)
        drain_jobs(db, now=daytime + timedelta(seconds=10), adapter=sim_adapter, notifier=sim_notifier)

        act = db.scalar(select(Action).where(Action.order_id == Order.id, Order.provider_order_id == "order_diag_drives_1"))
        assert act is not None
        assert act.status == "held"
        assert "merchant integration error" in act.decision_reason.lower()
        assert len(sim_notifier.sent) == 0


def test_mustfix1_hold_and_quiet_hours_requeue_and_followup_step2(bug_ctx) -> None:
    """Must fix 1 & Still open: held orders, quiet-hours deferrals, and step-2 follow-ups run automatically."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)  # 11:30 IST

    # Part A: Open incident -> order held -> incident resolved -> worker +35m later sends step 1 & schedules step 2
    with SessionFactory() as db:
        inc = Incident(
            id="inc_hold_resume",
            segment_json={"method": "upi", "vpa_handle": "oksbi"},
            started_at=daytime - timedelta(minutes=10),
            status="open",
            detector_version="sim_downtime_v1",
            evidence_json={"signal_types": ["provider_downtime"]},
        )
        db.add(inc)
        db.commit()

        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_hold_resume_1",
            run_after=daytime,
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_hold_resume_1",
                            "order_id": "order_hold_resume_1",
                            "amount": 90_000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "buyer@oksbi",
                            "created_at": int(daytime.timestamp()),
                        }
                    }
                }
            },
        )
        drain_jobs(db, now=daytime, adapter=sim_adapter, notifier=sim_notifier)
        drain_jobs(db, now=daytime + timedelta(seconds=10), adapter=sim_adapter, notifier=sim_notifier)

        act = db.scalar(select(Action).join(Order).where(Order.provider_order_id == "order_hold_resume_1"))
        assert act is not None and act.status == "held"
        # A 30-min recheck job MUST be pending!
        recheck_job = db.scalar(select(Job).where(Job.job_type == "schedule_recovery", Job.status == "pending"))
        assert recheck_job is not None

        # Resolve incident, then advance worker 3 hours later
        inc_db = db.get(Incident, "inc_hold_resume")
        inc_db.status = "resolved"
        inc_db.resolved_at = daytime + timedelta(minutes=25)
        db.commit()

        drain_jobs(db, now=daytime + timedelta(hours=3), adapter=sim_adapter, notifier=sim_notifier)
        refreshed = db.get(Action, act.id)
        assert refreshed.status == "sent"
        assert refreshed.link_id is not None

        # And a step-2 follow-up job (+12h) is now queued!
        step2_job = db.scalar(select(Job).where(Job.job_type == "schedule_recovery", Job.status == "pending"))
        assert step2_job is not None
        assert step2_job.payload_json["step"] == 2

        # At +15h05m (02:35 AM IST = quiet hours!), step 2 defers ('held') and re-queues for 09:00 IST
        drain_jobs(db, now=daytime + timedelta(hours=15, minutes=5), adapter=sim_adapter, notifier=sim_notifier)
        acts_night = db.scalars(select(Action).where(Action.order_id == refreshed.order_id).order_by(Action.step.asc())).all()
        assert len(acts_night) == 2
        assert acts_night[0].status == "sent" and acts_night[1].status == "held"

        # At +22h (09:30 AM IST = permitted window!), step 2 executes automatically
        drain_jobs(db, now=daytime + timedelta(hours=22), adapter=sim_adapter, notifier=sim_notifier)
        acts = db.scalars(select(Action).where(Action.order_id == refreshed.order_id)).all()
        assert len(acts) == 2
        assert all(a.status == "sent" for a in acts)

    # Part B: Quiet hours deferral re-queues for 09:00 IST + 5s and sends automatically
    quiet_night = datetime(2026, 1, 2, 18, 0, tzinfo=timezone.utc)  # 23:30 IST
    with SessionFactory() as db:
        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_quiet_requeue",
            run_after=quiet_night,
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_quiet_rq",
                            "order_id": "order_quiet_rq",
                            "amount": 60_000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "night@ybl",
                            "created_at": int(quiet_night.timestamp()),
                        }
                    }
                }
            },
        )
        drain_jobs(db, now=quiet_night, adapter=sim_adapter, notifier=sim_notifier)
        drain_jobs(db, now=quiet_night + timedelta(seconds=10), adapter=sim_adapter, notifier=sim_notifier)

        q_act = db.scalar(select(Action).join(Order).where(Order.provider_order_id == "order_quiet_rq"))
        assert q_act.status == "held"

        # Morning 09:01 IST (03:31 UTC on Jan 3) -> deferred job runs and sends!
        morning_ist = datetime(2026, 1, 3, 3, 31, tzinfo=timezone.utc)
        drain_jobs(db, now=morning_ist, adapter=sim_adapter, notifier=sim_notifier)
        assert db.get(Action, q_act.id).status == "sent"


def test_mustfix2_worker_auto_detects_and_auto_resolves_incidents(bug_ctx) -> None:
    """Must fix 2: detector updates open incidents to resolved when traffic returns to normal."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    base_ts = int(datetime(2026, 1, 5, 10, 0, tzinfo=timezone.utc).timestamp())

    with SessionFactory() as db:
        # 120 baseline attempts (8% failure)
        for i in range(120):
            ts = base_ts + i * 60
            db.add(Order(id=f"ord_ar_b_{i}", provider_order_id=f"pord_ar_b_{i}", amount=50000, currency="INR"))
            db.add(Payment(id=f"pay_ar_b_{i}", order_id=f"ord_ar_b_{i}", provider_payment_id=f"ppay_ar_b_{i}", status="FAILED" if i % 12 == 0 else "CAPTURED", method="upi", segment_fields_json={"method": "upi", "vpa_handle": "ptaxis"}, provider_updated_at=ts))
        # 20m spike (60 attempts @ 70% failure)
        spike_ts = base_ts + 7200
        for i in range(60):
            ts = spike_ts + i * 20
            db.add(Order(id=f"ord_ar_s_{i}", provider_order_id=f"pord_ar_s_{i}", amount=50000, currency="INR"))
            db.add(Payment(id=f"pay_ar_s_{i}", order_id=f"ord_ar_s_{i}", provider_payment_id=f"ppay_ar_s_{i}", status="FAILED" if i < 42 else "CAPTURED", method="upi", segment_fields_json={"method": "upi", "vpa_handle": "ptaxis"}, provider_updated_at=ts))
        db.commit()

    # Worker / detect opens incident
    r1 = client.post("/api/incidents/detect", headers=admin_hdr)
    assert r1.status_code == 200 and r1.json()["detected"] == 1
    inc_id = r1.json()["incident_ids"][0]

    # Now add 35 minutes of normal recovery traffic (8% failure, >= 20 attempts per 10m window)
    with SessionFactory() as db:
        rec_ts = spike_ts + 1200
        for i in range(105):
            ts = rec_ts + i * 20
            db.add(Order(id=f"ord_ar_r_{i}", provider_order_id=f"pord_ar_r_{i}", amount=50000, currency="INR"))
            db.add(Payment(id=f"pay_ar_r_{i}", order_id=f"ord_ar_r_{i}", provider_payment_id=f"ppay_ar_r_{i}", status="FAILED" if i % 12 == 0 else "CAPTURED", method="upi", segment_fields_json={"method": "upi", "vpa_handle": "ptaxis"}, provider_updated_at=ts))
        db.commit()

    # Re-detection resolves the open incident rather than skipping it!
    r2 = client.post("/api/incidents/detect", headers=admin_hdr)
    assert r2.status_code == 200
    assert r2.json()["detected"] == 0
    assert r2.json()["resolved"] == 1
    assert inc_id in r2.json()["resolved_ids"]


def test_mustfix3_approving_unclear_case_sends_while_preserving_safety_rules(bug_ctx) -> None:
    """Must fix 3: approving an 'unclear' case overrides uncertainty only, never safety/quiet-hours/limits."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)
    quiet_night = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)

    with SessionFactory() as db:
        inc = Incident(
            id="inc_unclear_01",
            segment_json={"method": "upi", "vpa_handle": "ibl"},
            started_at=daytime - timedelta(minutes=15),
            resolved_at=daytime - timedelta(minutes=1),
            status="resolved",
            detector_version="det_v1.0.0",
            evidence_json={"investigation": {"output": {"cause": "unclear", "unknowns": ["mixed_signals"], "human_review_required": True}}},
        )
        order = Order(
            id="ord_unclear_1",
            provider_order_id="pord_unclear_1",
            amount=80_000,
            currency="INR",
            status="unpaid",
            recovery_status="eligible",
            created_at=daytime,
        )
        db.add(inc)
        db.add(order)
        db.flush()
        act = execute_recovery_for_order(
            db,
            order_id=order.id,
            step=1,
            adapter=sim_adapter,
            notifier=sim_notifier,
            incident_id=inc.id,
            diagnosed_cause="unclear",
            diagnosis_uncertain=True,
            now_utc=daytime,
        )
        assert act.status == "pending_approval"
        act_id = act.id

    # 1. Approving during quiet hours STILL defers ('held')!
    app.dependency_overrides[get_now_utc] = lambda: quiet_night
    r_q = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_q.status_code == 200 and r_q.json()["status"] == "held"

    # Reset to pending_approval and approve during daytime -> overrides uncertainty and sends!
    with SessionFactory() as db:
        a = db.get(Action, act_id)
        a.status = "pending_approval"
        db.commit()

    app.dependency_overrides[get_now_utc] = lambda: daytime
    r_ok = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_ok.status_code == 200 and r_ok.json()["status"] == "sent"
    assert r_ok.json()["link_id"] is not None


def test_gap1_night_approval_requeues_with_approval_and_sends_in_morning(bug_ctx) -> None:
    """Gap 1: approving high-value order during quiet hours queues morning job preserving approval."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)      # 11:30 IST
    quiet_night = datetime(2026, 1, 1, 18, 0, tzinfo=timezone.utc)  # 23:30 IST
    morning_ist = datetime(2026, 1, 2, 3, 31, tzinfo=timezone.utc)  # 09:01 IST next day

    with SessionFactory() as db:
        order = Order(
            id="ord_hv_night",
            provider_order_id="pord_hv_night",
            amount=550_000,
            currency="INR",
            status="unpaid",
            recovery_status="eligible",
            created_at=daytime,
        )
        db.add(order)
        db.flush()
        act = execute_recovery_for_order(
            db,
            order_id=order.id,
            step=1,
            adapter=sim_adapter,
            notifier=sim_notifier,
            now_utc=daytime,
        )
        assert act.status == "pending_approval"
        act_id = act.id

    # Merchant approves at night -> held for quiet hours, with pending job preserving approval
    app.dependency_overrides[get_now_utc] = lambda: quiet_night
    r_night = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_night.status_code == 200
    assert r_night.json()["status"] == "held"

    with SessionFactory() as db:
        job = db.scalar(select(Job).where(Job.job_type == "schedule_recovery", Job.status == "pending"))
        assert job is not None
        assert job.payload_json["order_id"] == "ord_hv_night"
        assert job.payload_json["approved_by_merchant"] is True

        # Next morning at 09:01 IST -> worker sends automatically without re-asking for approval!
        drain_jobs(db, now=morning_ist, adapter=sim_adapter, notifier=sim_notifier)
        refreshed = db.get(Action, act_id)
        assert refreshed.status == "sent"
        assert refreshed.link_id is not None


def test_gap2_razorpay_downtime_webhooks_open_and_resolve_incidents(bug_ctx) -> None:
    """Gap 2: real payment.downtime.started / resolved webhooks open and resolve Incidents."""
    client, SessionFactory, settings, _, _ = bug_ctx
    t_start = 1700000000
    t_end = 1700001800

    started_body = json.dumps(
        {
            "event": "payment.downtime.started",
            "created_at": t_start,
            "payload": {
                "payment.downtime": {
                    "entity": {
                        "id": "down_rzp_001",
                        "entity": "payment.downtime",
                        "method": "upi",
                        "begin": t_start,
                        "end": None,
                        "status": "started",
                        "severity": "high",
                        "instrument": {"vpa_handle": "oksbi"},
                    }
                }
            },
        }
    ).encode("utf-8")

    r1 = client.post(
        "/webhooks/razorpay",
        content=started_body,
        headers={
            "X-Razorpay-Signature": _sign(started_body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_dt_start_1",
        },
    )
    assert r1.status_code == 200

    with SessionFactory() as db:
        drain_jobs(db)
        inc = db.scalar(select(Incident))
        assert inc is not None
        assert inc.status == "open"
        assert inc.segment_json == {"method": "upi", "vpa_handle": "oksbi"}
        inc_id = inc.id

    resolved_body = json.dumps(
        {
            "event": "payment.downtime.resolved",
            "created_at": t_end,
            "payload": {
                "payment.downtime": {
                    "entity": {
                        "id": "down_rzp_001",
                        "entity": "payment.downtime",
                        "method": "upi",
                        "begin": t_start,
                        "end": t_end,
                        "status": "resolved",
                        "severity": "high",
                        "instrument": {"vpa_handle": "oksbi"},
                    }
                }
            },
        }
    ).encode("utf-8")

    r2 = client.post(
        "/webhooks/razorpay",
        content=resolved_body,
        headers={
            "X-Razorpay-Signature": _sign(resolved_body, settings.razorpay_webhook_secret),
            "X-Razorpay-Event-Id": "evt_dt_res_1",
        },
    )
    assert r2.status_code == 200

    with SessionFactory() as db:
        drain_jobs(db)
        inc_after = db.get(Incident, inc_id)
        assert inc_after.status == "resolved"
        assert inc_after.resolved_at is not None


def test_gap3_max_hold_time_escalates_quiet_segment_to_merchant_review(bug_ctx) -> None:
    """Gap 3: held order on a quiet segment escalates to pending_approval after max_hold_hours."""
    client, SessionFactory, settings, sim_adapter, sim_notifier = bug_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    daytime = datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc)  # 09:30 IST

    with SessionFactory() as db:
        inc = Incident(
            id="inc_quiet_seg",
            segment_json={"method": "upi", "vpa_handle": "ibl"},
            started_at=daytime - timedelta(minutes=10),
            status="open",
            detector_version="det_v1.0.0",
            evidence_json={"signal_types": ["merchant_anomaly"]},
        )
        db.add(inc)
        db.commit()

        ingest_event(
            db,
            source="razorpay",
            event_type="payment.failed",
            provider_event_id="evt_quiet_seg_1",
            run_after=daytime,
            payload={
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_quiet_seg_1",
                            "order_id": "order_quiet_seg_1",
                            "amount": 75_000,
                            "currency": "INR",
                            "method": "upi",
                            "vpa": "buyer@ibl",
                            "created_at": int(daytime.timestamp()),
                        }
                    }
                }
            },
        )
        drain_jobs(db, now=daytime, adapter=sim_adapter, notifier=sim_notifier)
        drain_jobs(db, now=daytime + timedelta(seconds=10), adapter=sim_adapter, notifier=sim_notifier)

        act = db.scalar(select(Action).join(Order).where(Order.provider_order_id == "order_quiet_seg_1"))
        assert act.status == "held"
        act_id = act.id

        # 6.5 hours later (16:00 IST, still daytime) with incident STILL open -> escalates to pending_approval!
        later = daytime + timedelta(hours=6, minutes=30)
        drain_jobs(db, now=later, adapter=sim_adapter, notifier=sim_notifier)
        esc = db.get(Action, act_id)
        assert esc.status == "pending_approval"
        assert "max hold" in esc.decision_reason.lower()

    # Merchant approves -> sends immediately!
    app.dependency_overrides[get_now_utc] = lambda: daytime + timedelta(hours=6, minutes=35)
    r_app = client.post(f"/api/recovery-actions/{act_id}/approve", headers=admin_hdr)
    assert r_app.status_code == 200 and r_app.json()["status"] == "sent"
