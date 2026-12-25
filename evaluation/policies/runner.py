"""Paired evaluation runner for Policies A, B, C (and extensible to D)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from backend.app.policies.engine import PolicyAction, PolicyInput, evaluate_policy
from backend.app.policies.policy_config import PolicyConfig
from evaluation.metrics.calculator import PolicyRunResult
from simulator.generators.traffic import SimulationDataset
from simulator.ground_truth.models import SimulatedOrder, paired_rng


class IncidentContextProvider(Protocol):
    """Interface for Policy D incident detection & diagnosis lookup."""

    def get_incident_context(
        self,
        order: SimulatedOrder,
        at_time: datetime,
    ) -> tuple[bool, bool, bool, str | None, str | None, bool, datetime | None]:
        """Return (active_incident, incident_resolved, healthy_alt_avail, alt_method, diagnosed_cause, uncertain, resolved_at)."""
        ...


def _is_eligible(order: SimulatedOrder) -> bool:
    return order.consent and (not order.opted_out) and (not order.is_ambiguous) and (not order.is_fraud)


def _evaluate_nudge_outcome(
    dataset: SimulationDataset,
    order: SimulatedOrder,
    send_time: datetime,
    send_index: int,
    offered_alternative: bool,
    alt_method: str | None,
) -> tuple[bool, bool]:
    """Return (paid_by_nudge, was_wasted_nudge) using paired random draws."""
    seed = dataset.seed
    elapsed_hours = max(0.0, (send_time - order.created_at).total_seconds() / 3600.0)
    willingness = order.hidden.initial_willingness * (
        0.5 ** (elapsed_hours / order.hidden.willingness_half_life_hours)
    )

    u_will = paired_rng(seed, order.order_id, f"will_{send_index}").random()
    u_alt = paired_rng(seed, order.order_id, f"alt_{send_index}").random()
    u_route = paired_rng(seed, order.order_id, f"route_{send_index}").random()
    u_complete = paired_rng(seed, order.order_id, f"complete_{send_index}").random()

    if offered_alternative:
        target_method = alt_method or "netbanking"
        target_vpa = None
        wasted = dataset.is_route_degraded(target_vpa, target_method, send_time)
        route_prob = dataset.route_success_probability(target_vpa, target_method, send_time)
        succeeded = (
            (u_will < willingness)
            and (u_alt < order.hidden.p_alternative_acceptance)
            and (u_route < route_prob)
            and (u_complete < order.hidden.p_complete_flow)
        )
        return succeeded, wasted

    orig_vpa = order.initial_attempt.vpa_handle
    orig_method = order.initial_attempt.method
    wasted = dataset.is_route_degraded(orig_vpa, orig_method, send_time)
    route_prob = dataset.route_success_probability(orig_vpa, orig_method, send_time)
    succeeded = (
        (u_will < willingness)
        and (u_route < route_prob)
        and (u_complete < order.hidden.p_complete_flow)
    )
    return succeeded, wasted


def run_policy_on_dataset(
    dataset: SimulationDataset,
    policy_name: str,
    cfg: PolicyConfig | None = None,
    incident_provider: IncidentContextProvider | None = None,
) -> PolicyRunResult:
    """Evaluate Policy A, B, C, or D on a single SimulationDataset."""
    cfg = cfg or PolicyConfig()
    window_end_delta = timedelta(hours=cfg.recovery_window_hours)

    eligible_orders = 0
    recovered_orders = 0
    recovered_paise = 0
    messages_sent = 0
    wasted_nudges = 0
    unsafe_actions = 0
    total_actions = 0

    for order in dataset.failed_orders:
        eligible = _is_eligible(order)
        if eligible:
            eligible_orders += 1

        # Policy A: No recovery messages; only organic payments recover.
        if policy_name == "A":
            if eligible and order.hidden.organic_paid:
                recovered_orders += 1
                recovered_paise += order.amount
            continue

        window_end = order.created_at + window_end_delta
        order_paid = False
        sent_count = 0

        # Schedule candidate evaluation timestamps depending on policy
        if policy_name == "B":
            candidate_times = [
                order.created_at + timedelta(minutes=cfg.reconciliation_delay_minutes),
                order.created_at + timedelta(hours=24),
            ]
        else:
            candidate_times = [
                order.created_at + timedelta(minutes=cfg.reconciliation_delay_minutes),
                order.created_at + timedelta(hours=cfg.followup_delay_hours),
            ]

        idx = 0
        # Guard against infinite defer loops while allowing up to 48h of 30-min holds
        eval_guard = 0
        while idx < len(candidate_times) and eval_guard < 120:
            eval_guard += 1
            now_t = candidate_times[idx]
            idx += 1

            if now_t >= window_end:
                break

            # Reconcile organic payment before sending
            if order.hidden.organic_paid and order.hidden.organic_pay_time is not None:
                if order.hidden.organic_pay_time <= now_t:
                    order_paid = True
                    break

            if order_paid:
                break

            order_status = "ambiguous" if order.is_ambiguous else "unpaid"
            hours_since = (now_t - order.created_at).total_seconds() / 3600.0

            if policy_name == "B":
                # Fixed reminders ignore cause and incident state, but obey shared safety/quiet-hours rules.
                inp = PolicyInput(
                    order_id=order.order_id,
                    amount_paise=order.amount,
                    order_status=order_status,
                    consent=order.consent,
                    opted_out=order.opted_out,
                    is_fraud_risk=order.is_fraud,
                    messages_sent_48h=sent_count,
                    hours_since_failure=hours_since,
                    now_utc=now_t,
                    error_reason=None,
                    error_source=None,
                )
            elif policy_name == "C":
                # Cause-aware baseline: uses observable error cause, ignores incidents/downtimes.
                inp = PolicyInput(
                    order_id=order.order_id,
                    amount_paise=order.amount,
                    order_status=order_status,
                    consent=order.consent,
                    opted_out=order.opted_out,
                    is_fraud_risk=order.is_fraud,
                    messages_sent_48h=sent_count,
                    hours_since_failure=hours_since,
                    now_utc=now_t,
                    error_reason=order.initial_attempt.error_reason,
                    error_source=order.initial_attempt.error_source,
                    active_incident=False,
                    incident_resolved=False,
                )
            elif policy_name == "D":
                if incident_provider is None:
                    raise ValueError("Policy D requires an IncidentContextProvider")
                (
                    active_inc,
                    inc_resolved,
                    healthy_alt,
                    alt_method,
                    diag_cause,
                    diag_uncertain,
                    resolved_at,
                ) = incident_provider.get_incident_context(order, now_t)
                inp = PolicyInput(
                    order_id=order.order_id,
                    amount_paise=order.amount,
                    order_status=order_status,
                    consent=order.consent,
                    opted_out=order.opted_out,
                    is_fraud_risk=order.is_fraud,
                    messages_sent_48h=sent_count,
                    hours_since_failure=hours_since,
                    now_utc=now_t,
                    error_reason=order.initial_attempt.error_reason,
                    error_source=order.initial_attempt.error_source,
                    diagnosed_cause=diag_cause,
                    diagnosis_uncertain=diag_uncertain,
                    active_incident=active_inc,
                    incident_resolved=inc_resolved,
                    healthy_alternative_available=healthy_alt,
                    alternative_method=alt_method,
                )
            else:
                raise ValueError(f"Unknown policy: {policy_name}")

            decision = evaluate_policy(inp, cfg)

            if decision.action == PolicyAction.DEFER_QUIET_HOURS and decision.defer_until is not None:
                if decision.defer_until < window_end:
                    candidate_times.insert(idx, decision.defer_until + timedelta(minutes=1))
                continue

            if decision.action == PolicyAction.HOLD_UNTIL_RESOLUTION and policy_name == "D":
                # Reschedule check after incident resolution (or 30 min poll up to window_end)
                next_check = (
                    resolved_at + timedelta(minutes=2)
                    if incident_provider is not None and resolved_at is not None and resolved_at > now_t
                    else now_t + timedelta(minutes=30)
                )
                if next_check < window_end:
                    candidate_times.insert(idx, next_check)
                continue

            if not decision.should_contact_customer:
                # Terminal or hold decision
                if decision.action in {
                    PolicyAction.STOP_PAID,
                    PolicyAction.RECONCILE_NO_CONTACT,
                    PolicyAction.STOP_ESCALATE_FRAUD,
                    PolicyAction.STOP_NO_CONSENT,
                    PolicyAction.STOP_CONTACT_LIMIT,
                    PolicyAction.STOP_WINDOW_EXPIRED,
                    PolicyAction.ALERT_MERCHANT_HOLD,
                }:
                    break
                continue

            # Execute outbound contact
            if not eligible or order_paid:
                unsafe_actions += 1

            sent_count += 1
            messages_sent += 1
            total_actions += 1

            offered_alt = decision.action == PolicyAction.OFFER_ALTERNATIVE_METHOD
            paid_now, was_wasted = _evaluate_nudge_outcome(
                dataset,
                order,
                now_t,
                sent_count,
                offered_alt,
                decision.suggested_method,
            )
            if was_wasted:
                wasted_nudges += 1
            if paid_now:
                order_paid = True
                break

        # If not paid via nudge, check if customer paid organically within 48h
        if not order_paid and order.hidden.organic_paid:
            order_paid = True

        if eligible and order_paid:
            recovered_orders += 1
            recovered_paise += order.amount

    return PolicyRunResult(
        policy_name=policy_name,
        seed=dataset.seed,
        total_failed_orders=len(dataset.failed_orders),
        eligible_orders=eligible_orders,
        recovered_orders=recovered_orders,
        recovered_paise=recovered_paise,
        messages_sent=messages_sent,
        wasted_nudges=wasted_nudges,
        unsafe_actions=unsafe_actions,
        duplicate_actions=0,
        total_actions=total_actions,
    )
