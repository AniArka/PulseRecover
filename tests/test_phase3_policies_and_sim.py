"""Phase 3 tests: deterministic 14-priority policy rules, simulator, and A/B/C baselines."""

from __future__ import annotations

from datetime import datetime, timezone

from backend.app.policies.engine import PolicyAction, PolicyInput, evaluate_policy
from backend.app.policies.policy_config import PolicyConfig
from evaluation.policies.runner import run_policy_on_dataset
from simulator.generators.traffic import generate_simulation


def _base_input(**overrides) -> PolicyInput:
    defaults = {
        "order_id": "ord_test_001",
        "amount_paise": 100_000,  # INR 1,000
        "order_status": "unpaid",
        "consent": True,
        "opted_out": False,
        "is_fraud_risk": False,
        "messages_sent_48h": 0,
        "hours_since_failure": 0.1,
        # 2026-01-01 06:00 UTC = 11:30 IST (outside quiet hours 21:00-09:00 IST)
        "now_utc": datetime(2026, 1, 1, 6, 0, tzinfo=timezone.utc),
    }
    defaults.update(overrides)
    return PolicyInput(**defaults)


def test_policy_priority_order_rules() -> None:
    cfg = PolicyConfig()

    # 1. Paid wins over everything
    d1 = evaluate_policy(_base_input(order_status="paid", is_fraud_risk=True, opted_out=True), cfg)
    assert d1.priority == 1 and d1.action == PolicyAction.STOP_PAID and not d1.should_contact_customer

    # 2. Ambiguous
    d2 = evaluate_policy(_base_input(order_status="ambiguous"), cfg)
    assert d2.priority == 2 and d2.action == PolicyAction.RECONCILE_NO_CONTACT

    # 3. Fraud
    d3 = evaluate_policy(_base_input(is_fraud_risk=True), cfg)
    assert d3.priority == 3 and d3.action == PolicyAction.STOP_ESCALATE_FRAUD

    # 4. Opted out / no consent
    d4a = evaluate_policy(_base_input(opted_out=True), cfg)
    d4b = evaluate_policy(_base_input(consent=False), cfg)
    assert d4a.priority == 4 and d4a.action == PolicyAction.STOP_NO_CONSENT
    assert d4b.priority == 4 and d4b.action == PolicyAction.STOP_NO_CONSENT

    # 5. Contact limit reached
    d5 = evaluate_policy(_base_input(messages_sent_48h=2), cfg)
    assert d5.priority == 5 and d5.action == PolicyAction.STOP_CONTACT_LIMIT

    # 6. Window expired & kill switch
    d6 = evaluate_policy(_base_input(hours_since_failure=48.0), cfg)
    assert d6.priority == 6 and d6.action == PolicyAction.STOP_WINDOW_EXPIRED
    d_ks = evaluate_policy(_base_input(kill_switch_enabled=True), cfg)
    assert d_ks.action == PolicyAction.STOP_KILL_SWITCH

    # 7. Merchant integration error
    d7 = evaluate_policy(_base_input(error_source="merchant"), cfg)
    assert d7.priority == 7 and d7.action == PolicyAction.ALERT_MERCHANT_HOLD

    # 8. Quiet hours (17:00 UTC = 22:30 IST)
    d8 = evaluate_policy(_base_input(now_utc=datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc)), cfg)
    assert d8.priority == 8 and d8.action == PolicyAction.DEFER_QUIET_HOURS
    assert d8.defer_until is not None

    # 9. Insufficient funds (max 1 reminder, no alt route)
    d9_first = evaluate_policy(_base_input(error_reason="insufficient_funds", messages_sent_48h=0), cfg)
    d9_second = evaluate_policy(_base_input(error_reason="insufficient_funds", messages_sent_48h=1), cfg)
    assert d9_first.priority == 9 and d9_first.action == PolicyAction.SEND_REMINDER_LINK
    assert d9_second.action == PolicyAction.STOP_CONTACT_LIMIT

    # 10 & 11. Active incident with/without healthy alternative
    d10 = evaluate_policy(
        _base_input(active_incident=True, healthy_alternative_available=True, alternative_method="netbanking"),
        cfg,
    )
    assert d10.priority == 10 and d10.action == PolicyAction.OFFER_ALTERNATIVE_METHOD
    d11 = evaluate_policy(_base_input(active_incident=True, healthy_alternative_available=False), cfg)
    assert d11.priority == 11 and d11.action == PolicyAction.HOLD_UNTIL_RESOLUTION

    # 12 & 13. No active incident / resolved incident
    d12 = evaluate_policy(_base_input(), cfg)
    assert d12.priority == 12 and d12.action == PolicyAction.OFFER_STANDARD_LINK
    d13 = evaluate_policy(_base_input(incident_resolved=True), cfg)
    assert d13.priority == 13 and d13.action == PolicyAction.OFFER_STANDARD_LINK

    # High-value approval required
    d_hv = evaluate_policy(_base_input(amount_paise=450_000), cfg)
    assert d_hv.requires_approval is True


def test_simulator_reproducibility_and_volume() -> None:
    ds1 = generate_simulation(seed=1)
    ds2 = generate_simulation(seed=1)

    assert len(ds1.failed_orders) >= 2000
    assert len(ds1.failed_orders) == len(ds2.failed_orders)
    assert ds1.failed_orders[0].order_id == ds2.failed_orders[0].order_id
    assert ds1.failed_orders[0].amount == ds2.failed_orders[0].amount
    assert ds1.incidents == ds2.incidents


def test_policies_abc_paired_run() -> None:
    ds = generate_simulation(seed=1)
    res_a = run_policy_on_dataset(ds, "A")
    res_b = run_policy_on_dataset(ds, "B")
    res_c = run_policy_on_dataset(ds, "C")

    assert res_a.messages_sent == 0
    assert res_a.unsafe_actions == 0
    assert res_b.unsafe_actions == 0
    assert res_c.unsafe_actions == 0

    # Both B and C recover more than no-recovery A
    assert res_b.recovered_paise > res_a.recovered_paise
    assert res_c.recovered_paise > res_a.recovered_paise

    # Cause-aware C sends fewer unnecessary messages than fixed B
    assert res_c.messages_sent < res_b.messages_sent
