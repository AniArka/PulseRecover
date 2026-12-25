"""Deterministic strictly-ordered priority recovery policy engine.

Evaluates rules strictly in priority order; first match wins, and every rule
returns a unique priority matching its exact evaluation order (1..19).
The AI investigator may supply a validated cause label or uncertainty flags,
but never authorizes actions outside this deterministic table.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from backend.app.policies.policy_config import PolicyConfig


class PolicyAction(str, Enum):
    STOP_PAID = "stop_paid"
    RECONCILE_NO_CONTACT = "reconcile_no_contact"
    STOP_ESCALATE_FRAUD = "stop_escalate_fraud"
    STOP_NO_CONSENT = "stop_no_consent"
    STOP_CONTACT_LIMIT = "stop_contact_limit"
    STOP_WINDOW_EXPIRED = "stop_window_expired"
    STOP_KILL_SWITCH = "stop_kill_switch"
    ALERT_MERCHANT_HOLD = "alert_merchant_hold"
    DEFER_QUIET_HOURS = "defer_quiet_hours"
    SEND_REMINDER_LINK = "send_reminder_link"
    OFFER_ALTERNATIVE_METHOD = "offer_alternative_method"
    HOLD_UNTIL_RESOLUTION = "hold_until_resolution"
    OFFER_STANDARD_LINK = "offer_standard_link"
    HUMAN_REVIEW_NO_CONTACT = "human_review_no_contact"


@dataclass(frozen=True)
class PolicyInput:
    order_id: str
    amount_paise: int
    order_status: str  # unpaid | paid | cancelled | closed | ambiguous
    consent: bool
    opted_out: bool
    is_fraud_risk: bool
    messages_sent_48h: int
    hours_since_failure: float
    now_utc: datetime
    # Observable / diagnosed cause context
    error_reason: str | None = None
    error_source: str | None = None
    diagnosed_cause: str | None = None
    diagnosis_uncertain: bool = False
    # Incident context (disabled in Policy C; active in Policy D)
    active_incident: bool = False
    incident_resolved: bool = False
    healthy_alternative_available: bool = False
    alternative_method: str | None = None
    # Controls
    kill_switch_enabled: bool = False
    approved_by_merchant: bool = False


@dataclass(frozen=True)
class PolicyDecision:
    priority: int
    action: PolicyAction
    reason: str
    should_contact_customer: bool
    requires_approval: bool = False
    defer_until: datetime | None = None
    suggested_method: str | None = None


def evaluate_policy(inp: PolicyInput, cfg: PolicyConfig | None = None) -> PolicyDecision:
    """Evaluate the deterministic priority policy table (priorities 1..19); first match wins."""
    cfg = cfg or PolicyConfig()
    high_value = inp.amount_paise >= cfg.high_value_approval_threshold_paise

    # 1. Order already paid
    if inp.order_status == "paid":
        return PolicyDecision(1, PolicyAction.STOP_PAID, "Order already paid; recovery complete", False)

    # 2. Payment/order state ambiguous (or cancelled/closed)
    if inp.order_status in {"ambiguous", "cancelled", "closed"}:
        return PolicyDecision(
            2,
            PolicyAction.RECONCILE_NO_CONTACT,
            f"Order state '{inp.order_status}' requires reconciliation; no contact",
            False,
        )

    # 3. Fraud / risk reason
    if inp.is_fraud_risk:
        return PolicyDecision(
            3, PolicyAction.STOP_ESCALATE_FRAUD, "Fraud or risk signal detected; stop and escalate", False
        )

    # 4. Customer opted out or required consent absent
    if inp.opted_out or not inp.consent:
        return PolicyDecision(
            4, PolicyAction.STOP_NO_CONSENT, "Customer opted out or missing consent; no contact", False
        )

    # 5. Contact limit reached
    if inp.messages_sent_48h >= cfg.max_messages_48h:
        return PolicyDecision(
            5, PolicyAction.STOP_CONTACT_LIMIT, "Contact limit reached within 48h; exhausted", False
        )

    # 6. Recovery window expired
    if inp.hours_since_failure >= cfg.recovery_window_hours:
        return PolicyDecision(
            6, PolicyAction.STOP_WINDOW_EXPIRED, "48h recovery window expired; exhausted", False
        )

    # 7. Global kill switch (after terminal/safety stops, before any outbound/new action)
    if inp.kill_switch_enabled:
        return PolicyDecision(
            7, PolicyAction.STOP_KILL_SWITCH, "Global kill switch enabled; execution paused", False
        )

    # 8. Merchant integration error supported by observable evidence or validated diagnosis
    is_merchant_error = (
        inp.diagnosed_cause == "merchant_integration_error"
        or inp.error_source == "merchant"
        or inp.error_reason == "merchant_config_invalid"
    )
    if is_merchant_error:
        return PolicyDecision(
            8,
            PolicyAction.ALERT_MERCHANT_HOLD,
            "Merchant integration error; alert merchant and hold customer nudges",
            False,
        )

    # 9. Uncertainty / contradictory evidence escalates to human review without contacting customer
    # (Merchant approval overrides ONLY this uncertainty check, never safety/consent/quiet-hours/limits)
    if inp.diagnosis_uncertain and not inp.approved_by_merchant:
        return PolicyDecision(
            9,
            PolicyAction.HUMAN_REVIEW_NO_CONTACT,
            "Diagnosis has unknowns or contradictory evidence; hold for human review",
            False,
            requires_approval=True,
        )

    # 10. Quiet hours
    if cfg.is_quiet_hours(inp.now_utc):
        return PolicyDecision(
            10,
            PolicyAction.DEFER_QUIET_HOURS,
            "Quiet hours in merchant timezone; defer until permitted window",
            False,
            defer_until=cfg.next_permitted_time(inp.now_utc),
        )

    # 11-12. Insufficient funds (at most one later reminder; never offer alt route as a fix)
    if inp.error_reason == "insufficient_funds":
        if inp.messages_sent_48h >= cfg.max_insufficient_funds_reminders:
            return PolicyDecision(
                11,
                PolicyAction.STOP_CONTACT_LIMIT,
                "Insufficient-funds reminder limit (1) reached",
                False,
            )
        return PolicyDecision(
            12,
            PolicyAction.SEND_REMINDER_LINK,
            "Insufficient funds; send at most one later Standard Payment Link reminder",
            True,
            requires_approval=high_value,
            suggested_method="standard_link",
        )

    # 13. Active incident and verified healthy alternative method available
    if inp.active_incident and inp.healthy_alternative_available:
        return PolicyDecision(
            13,
            PolicyAction.OFFER_ALTERNATIVE_METHOD,
            f"Active incident; offer healthy alternative ({inp.alternative_method or 'standard_link'})",
            True,
            requires_approval=high_value,
            suggested_method=inp.alternative_method or "standard_link",
        )

    # 14-16. Active incident and no healthy alternative known
    if inp.active_incident and not inp.healthy_alternative_available:
        if inp.hours_since_failure >= cfg.max_hold_hours:
            if inp.approved_by_merchant:
                return PolicyDecision(
                    14,
                    PolicyAction.OFFER_STANDARD_LINK,
                    "Max hold time exceeded and merchant approved; offer Standard Payment Link",
                    True,
                    requires_approval=False,
                    suggested_method="standard_link",
                )
            return PolicyDecision(
                15,
                PolicyAction.HUMAN_REVIEW_NO_CONTACT,
                f"Active incident hold exceeded {cfg.max_hold_hours}h max hold; escalate to merchant review",
                False,
                requires_approval=True,
            )
        return PolicyDecision(
            16,
            PolicyAction.HOLD_UNTIL_RESOLUTION,
            "Active incident and no healthy alternative known; hold nudge until resolution",
            False,
        )

    # 17. No active incident and order remains eligible
    if not inp.active_incident and not inp.incident_resolved:
        return PolicyDecision(
            17,
            PolicyAction.OFFER_STANDARD_LINK,
            "No active incident and order eligible; offer Standard Payment Link",
            True,
            requires_approval=high_value,
            suggested_method="standard_link",
        )

    # 18. Incident resolved and order remains eligible
    if inp.incident_resolved:
        return PolicyDecision(
            18,
            PolicyAction.OFFER_STANDARD_LINK,
            "Incident resolved and order eligible; offer Standard Payment Link",
            True,
            requires_approval=high_value,
            suggested_method="standard_link",
        )

    # 19. Otherwise (defensive fallback)
    return PolicyDecision(19, PolicyAction.HUMAN_REVIEW_NO_CONTACT, "No matching automated rule", False)
