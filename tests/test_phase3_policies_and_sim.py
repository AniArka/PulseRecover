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

    # 6. Window expired beats 7. Kill switch
    d6 = evaluate_policy(_base_input(hours_since_failure=48.0, kill_switch_enabled=True), cfg)
    assert d6.priority == 6 and d6.action == PolicyAction.STOP_WINDOW_EXPIRED
    d7_ks = evaluate_policy(_base_input(kill_switch_enabled=True, error_source="merchant"), cfg)
    assert d7_ks.priority == 7 and d7_ks.action == PolicyAction.STOP_KILL_SWITCH

    # 8. Merchant integration error beats 9. Uncertainty
    d8 = evaluate_policy(_base_input(error_source="merchant", diagnosis_uncertain=True), cfg)
    assert d8.priority == 8 and d8.action == PolicyAction.ALERT_MERCHANT_HOLD

    # 9. Uncertain diagnosis beats 10. Quiet hours
    quiet_utc = datetime(2026, 1, 1, 17, 0, tzinfo=timezone.utc)
    d9 = evaluate_policy(_base_input(diagnosis_uncertain=True, now_utc=quiet_utc), cfg)
    assert d9.priority == 9 and d9.action == PolicyAction.HUMAN_REVIEW_NO_CONTACT

    # 10. Quiet hours (17:00 UTC = 22:30 IST) beats 11/12. Insufficient funds
    d10 = evaluate_policy(_base_input(now_utc=quiet_utc, error_reason="insufficient_funds"), cfg)
    assert d10.priority == 10 and d10.action == PolicyAction.DEFER_QUIET_HOURS
    assert d10.defer_until is not None

    # 11-12. Insufficient funds (max 1 reminder, no alt route)
    d11 = evaluate_policy(_base_input(error_reason="insufficient_funds", messages_sent_48h=1), cfg)
    d12 = evaluate_policy(_base_input(error_reason="insufficient_funds", messages_sent_48h=0), cfg)
    assert d11.priority == 11 and d11.action == PolicyAction.STOP_CONTACT_LIMIT
    assert d12.priority == 12 and d12.action == PolicyAction.SEND_REMINDER_LINK

    # 13 & 14-16. Active incident with/without healthy alternative
    d13 = evaluate_policy(
        _base_input(active_incident=True, healthy_alternative_available=True, alternative_method="netbanking"),
        cfg,
    )
    assert d13.priority == 13 and d13.action == PolicyAction.OFFER_ALTERNATIVE_METHOD
    d14 = evaluate_policy(
        _base_input(
            active_incident=True,
            healthy_alternative_available=False,
            hours_since_failure=7.0,
            approved_by_merchant=True,
        ),
        cfg,
    )
    assert d14.priority == 14 and d14.action == PolicyAction.OFFER_STANDARD_LINK
    d15 = evaluate_policy(
        _base_input(active_incident=True, healthy_alternative_available=False, hours_since_failure=7.0),
        cfg,
    )
    assert d15.priority == 15 and d15.action == PolicyAction.HUMAN_REVIEW_NO_CONTACT
    d16 = evaluate_policy(_base_input(active_incident=True, healthy_alternative_available=False), cfg)
    assert d16.priority == 16 and d16.action == PolicyAction.HOLD_UNTIL_RESOLUTION

    # 17 & 18. No active incident / resolved incident
    d17 = evaluate_policy(_base_input(), cfg)
    assert d17.priority == 17 and d17.action == PolicyAction.OFFER_STANDARD_LINK
    d18 = evaluate_policy(_base_input(incident_resolved=True), cfg)
    assert d18.priority == 18 and d18.action == PolicyAction.OFFER_STANDARD_LINK

    # Assert every rule produces a strictly unique priority matching evaluation order
    priorities = [d1.priority, d2.priority, d3.priority, d4a.priority, d5.priority, d6.priority, d7_ks.priority, d8.priority, d9.priority, d10.priority, d11.priority, d12.priority, d13.priority, d14.priority, d15.priority, d16.priority, d17.priority, d18.priority]
    assert priorities == list(range(1, 19))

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
