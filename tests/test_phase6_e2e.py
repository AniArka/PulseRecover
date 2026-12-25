"""Phase 6 end-to-end correctness tests (executor, crash/timeout recovery, kill switch, demo flow)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.app.config import Settings, get_settings
from backend.app.db.models import Action, Order
from backend.app.db.session import create_db_engine, create_session_factory, get_db, init_db
from backend.app.ingestion.service import ingest_event
from backend.app.main import app
from backend.app.api.routes import get_notifier, get_now_utc, get_payment_link_adapter
from backend.app.recovery.executor import execute_recovery_for_order
from backend.app.recovery.notifications import SimulatedNotificationSender
from backend.app.recovery.payment_links import PaymentLinkResult, SimulatedPaymentLinkAdapter
from backend.app.worker.runner import drain_jobs

DAYTIME_UTC = datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc)  # 11:30 IST


@pytest.fixture()
def e2e_ctx(tmp_path):
    db_url = f"sqlite:///{tmp_path / 'e2e.db'}"
    engine = create_db_engine(db_url)
    init_db(engine)
    SessionFactory = create_session_factory(engine)
    settings = Settings(
        app_env="development",
        database_url=db_url,
        razorpay_webhook_secret="whsec_test",
        simulator_api_key="sim_secret",
        admin_api_key="admin_secret",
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
    app.dependency_overrides[get_now_utc] = lambda: DAYTIME_UTC

    client = TestClient(app)
    yield client, SessionFactory, settings, sim_adapter, sim_notifier
    app.dependency_overrides.clear()
    engine.dispose()


def test_end_to_end_demo_flow_and_late_failure_blocked(e2e_ctx) -> None:
    client, SessionFactory, settings, sim_adapter, sim_notifier = e2e_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}
    sim_hdr = {"X-Simulator-Key": settings.simulator_api_key}

    # 1. Seed demo incident + standard order + high-value order (holds by default during active incident)
    seed_resp = client.post("/dev/simulator/seed-demo", headers=sim_hdr)
    assert seed_resp.status_code == 200
    seed_data = seed_resp.json()
    inc_id = seed_data["incident_id"]

    # During open incident, both orders are held by default (no wasted nudges sent)
    actions_held = client.get("/api/recovery-actions", headers=admin_hdr).json()
    assert len(actions_held) == 2
    assert all(a["status"] == "held" for a in actions_held)

    # 2. Resolve the incident, then advance worker by 35 minutes -> re-check fires automatically
    res_resp = client.post(
        "/dev/simulator/downtime",
        headers=sim_hdr,
        json={"method": "upi", "vpa_handle": "oksbi", "status": "resolved"},
    )
    assert res_resp.status_code == 200

    with SessionFactory() as db:
        drain_jobs(
            db,
            adapter=sim_adapter,
            notifier=sim_notifier,
            now=DAYTIME_UTC + timedelta(minutes=35),
        )

    # 3. Standard order is now 'sent', high-value order is 'pending_approval'; approve high-value
    actions = client.get("/api/recovery-actions", headers=admin_hdr).json()
    pending = [a for a in actions if a["status"] == "pending_approval"]
    assert len(pending) == 1
    app_resp = client.post(f"/api/recovery-actions/{pending[0]['id']}/approve", headers=admin_hdr)
    assert app_resp.status_code == 200
    assert app_resp.json()["status"] == "sent"
    assert app_resp.json()["link_id"].startswith("plink_sim")

    # 4. Complete payment on standard order via simulated capture, then inject late failure
    std_order_id = [o_id for o_id in seed_data["order_ids"] if o_id != pending[0]["order_id"]][0]
    with SessionFactory() as db:
        std_order = db.get(Order, std_order_id)
        prov_order_id = std_order.provider_order_id

    cap_resp = client.post(
        "/dev/simulator/events",
        headers=sim_hdr,
        json={
            "event_type": "payment.captured",
            "provider_event_id": "evt_demo_cap_01",
            "payload": {
                "payment": {
                    "id": "pay_demo_cap_01",
                    "order_id": prov_order_id,
                    "amount": 125000,
                    "method": "netbanking",
                    "bank": "CNRB",
                    "created_at": 1700000500,
                }
            },
        },
    )
    assert cap_resp.status_code == 200

    # Inject older late failure for same order
    late_resp = client.post(
        "/dev/simulator/events",
        headers=sim_hdr,
        json={
            "event_type": "payment.failed",
            "provider_event_id": "evt_demo_late_fail",
            "payload": {
                "payment": {
                    "id": "pay_demo_late_fail",
                    "order_id": prov_order_id,
                    "amount": 125000,
                    "method": "upi",
                    "error_code": "GATEWAY_ERROR",
                    "created_at": 1700000100,
                }
            },
        },
    )
    assert late_resp.status_code == 200

    # Verify order stays paid, step-2 recovery is blocked, and timeline + metrics reflect it
    tl = client.get(f"/api/orders/{std_order_id}/timeline", headers=admin_hdr).json()
    assert tl["order"]["status"] == "paid"
    assert tl["order"]["recovery_status"] == "completed"
    assert any(a["decision"] == "keep_paid" for a in tl["audit_log"])

    metrics = client.get("/api/metrics", headers=admin_hdr).json()
    assert metrics["live"]["recovered_orders"] == 1
    assert metrics["live"]["recovered_gmv_inr"] == 1250.0


def test_payment_succeeds_or_opt_out_blocks_send(e2e_ctx) -> None:
    _, SessionFactory, _, sim_adapter, sim_notifier = e2e_ctx
    with SessionFactory() as db:
        # Order A: succeeds between decision and send
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id="evt_blk_1",
            payload={"payment": {"id": "pay_blk_1", "order_id": "ord_ext_1", "amount": 50000, "method": "upi", "created_at": 100}},
        )
        # Order B: customer opts out before send
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id="evt_blk_2",
            payload={"payment": {"id": "pay_blk_2", "order_id": "ord_ext_2", "amount": 50000, "method": "upi", "created_at": 100}},
        )
        drain_jobs(db)

        # Capture order A before executor runs
        ingest_event(
            db,
            source="simulator",
            event_type="payment.captured",
            provider_event_id="evt_blk_1_cap",
            payload={"payment": {"id": "pay_blk_1_cap", "order_id": "ord_ext_1", "amount": 50000, "method": "netbanking", "created_at": 200}},
        )
        drain_jobs(db)

        o1 = db.scalar(select(Order).where(Order.provider_order_id == "ord_ext_1"))
        o2 = db.scalar(select(Order).where(Order.provider_order_id == "ord_ext_2"))
        o2.opted_out = True
        db.commit()

        a1 = execute_recovery_for_order(db, order_id=o1.id, step=1, adapter=sim_adapter, notifier=sim_notifier, now_utc=DAYTIME_UTC)
        a2 = execute_recovery_for_order(db, order_id=o2.id, step=1, adapter=sim_adapter, notifier=sim_notifier, now_utc=DAYTIME_UTC)

        assert a1.status == "blocked" and a1.link_id is None
        assert a2.status == "blocked" and a2.link_id is None
        assert len(sim_notifier.sent) == 0


def test_crash_and_timeout_reconcile_without_duplicate_links(e2e_ctx) -> None:
    _, SessionFactory, _, _, sim_notifier = e2e_ctx

    class TimeoutAfterAcceptAdapter:
        def __init__(self) -> None:
            self.created: dict[str, PaymentLinkResult] = {}
            self.create_calls = 0

        def create_standard_link(self, *, amount_paise, currency, reference_id, description):
            self.create_calls += 1
            res = PaymentLinkResult(
                link_id="plink_timeout_001",
                short_url="https://rzp.io/rzp/timeout01",
                reference_id=reference_id,
                status="created",
                provider="mock",
            )
            self.created[reference_id] = res
            raise TimeoutError("Read timed out after provider accepted")

        def find_by_reference(self, reference_id):
            return self.created.get(reference_id)

    adapter = TimeoutAfterAcceptAdapter()
    with SessionFactory() as db:
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id="evt_to_1",
            payload={"payment": {"id": "pay_to_1", "order_id": "ord_ext_to", "amount": 50000, "method": "upi", "created_at": int(DAYTIME_UTC.timestamp())}},
        )
        drain_jobs(db)
        order = db.scalar(select(Order).where(Order.provider_order_id == "ord_ext_to"))

        act = execute_recovery_for_order(db, order_id=order.id, step=1, adapter=adapter, notifier=sim_notifier, now_utc=DAYTIME_UTC)
        assert act.status == "sent"
        assert act.link_id == "plink_timeout_001"
        assert adapter.create_calls == 1

        # Re-running same step (crash/retry) returns existing action with zero extra link calls
        act2 = execute_recovery_for_order(db, order_id=order.id, step=1, adapter=adapter, notifier=sim_notifier, now_utc=DAYTIME_UTC)
        assert act2.id == act.id
        assert adapter.create_calls == 1
        assert len(sim_notifier.sent) == 1


def test_kill_switch_stops_all_new_actions(e2e_ctx) -> None:
    client, SessionFactory, settings, sim_adapter, sim_notifier = e2e_ctx
    admin_hdr = {"X-Admin-Key": settings.admin_api_key}

    ks_resp = client.post("/api/recovery/kill-switch", headers=admin_hdr, json={"enabled": True})
    assert ks_resp.status_code == 200
    assert ks_resp.json()["kill_switch_enabled"] is True

    with SessionFactory() as db:
        ingest_event(
            db,
            source="simulator",
            event_type="payment.failed",
            provider_event_id="evt_ks_1",
            payload={"payment": {"id": "pay_ks_1", "order_id": "ord_ext_ks", "amount": 50000, "method": "upi", "created_at": int(DAYTIME_UTC.timestamp())}},
        )
        drain_jobs(db)
        order = db.scalar(select(Order).where(Order.provider_order_id == "ord_ext_ks"))
        act = execute_recovery_for_order(db, order_id=order.id, step=1, adapter=sim_adapter, notifier=sim_notifier, now_utc=DAYTIME_UTC)
        assert act.status == "blocked"
        assert act.link_id is None
        assert "kill switch" in act.decision_reason.lower()
        assert len(sim_notifier.sent) == 0
