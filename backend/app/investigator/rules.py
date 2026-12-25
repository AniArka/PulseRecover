"""Deterministic rules-only baseline investigator classifier."""

from __future__ import annotations

import time

from backend.app.investigator.schemas import (
    CauseLabel,
    InvestigationOutput,
    InvestigationRecord,
)
from backend.app.investigator.tools import (
    IncidentEvidenceBundle,
    ReadOnlyInvestigatorTools,
)

RULES_VERSION = "rules_v1.0.0"


def classify_incident_rules(bundle: IncidentEvidenceBundle) -> InvestigationRecord:
    """Classify an incident deterministically using bounded read-only tools."""
    t0 = time.perf_counter()
    tools = ReadOnlyInvestigatorTools(bundle)

    stats = tools.segment_stats()
    dt = tools.active_downtimes()
    err = tools.error_breakdown()
    chg = tools.recent_changes()

    stats_id = stats["evidence_id"]
    dt_id = dt["evidence_id"]
    err_id = err["evidence_id"]
    chg_id = chg["evidence_id"]

    total_fail = max(1, err["total_failures"])
    by_reason = err["by_reason"]
    by_source = err["by_source"]
    by_code = err["by_code"]

    unknowns: list[str] = []
    contradictory: list[str] = []
    supporting: list[str] = [stats_id]

    if dt["count"] == 0:
        unknowns.append("provider_status_not_verified")
    if not bundle.segment.get("vpa_handle") and not bundle.segment.get("bank"):
        unknowns.append("missing_bank_or_vpa_identifier")

    # 1. False alarm / no incident
    if dt["count"] == 0 and (stats["attempts"] < 20 or stats["effect_pp"] < 0.15):
        out = InvestigationOutput(
            incident_id=bundle.incident_id,
            cause=CauseLabel.NO_INCIDENT,
            confidence=0.85,
            supporting_evidence_ids=[stats_id, dt_id],
            contradictory_evidence_ids=[],
            unknowns=unknowns,
            recommended_hint="standard_recovery",
            human_review_required=False,
        )
        return _wrap_record(out, tools.tool_calls_used, t0)

    # 2. Merchant integration error
    merchant_share = (
        by_source.get("merchant", 0) + by_reason.get("merchant_config_invalid", 0)
    ) / total_fail
    has_recent_change = chg["count"] > 0
    bad_req_share = by_code.get("BAD_REQUEST_ERROR", 0) / total_fail
    if merchant_share >= 0.40 or (
        has_recent_change and bad_req_share >= 0.40
    ):
        supporting.append(err_id)
        if has_recent_change:
            supporting.append(chg_id)
        if dt["count"] > 0:
            contradictory.append(dt_id)
        out = InvestigationOutput(
            incident_id=bundle.incident_id,
            cause=CauseLabel.MERCHANT_INTEGRATION_ERROR,
            confidence=0.88 if has_recent_change else 0.78,
            supporting_evidence_ids=supporting,
            contradictory_evidence_ids=contradictory,
            unknowns=unknowns,
            recommended_hint="alert_merchant_hold",
            human_review_required=True,
        )
        return _wrap_record(out, tools.tool_calls_used, t0)

    # 3. Customer-side insufficient funds spike
    insuff_share = by_reason.get("insufficient_funds", 0) / total_fail
    if insuff_share >= 0.40 and dt["count"] == 0:
        supporting.append(err_id)
        out = InvestigationOutput(
            incident_id=bundle.incident_id,
            cause=CauseLabel.CUSTOMER_SIDE_SPIKE,
            confidence=0.82,
            supporting_evidence_ids=supporting,
            contradictory_evidence_ids=[],
            unknowns=unknowns,
            recommended_hint="standard_recovery",
            human_review_required=False,
        )
        return _wrap_record(out, tools.tool_calls_used, t0)

    # 4. Bank degradation (provider downtime on bank/VPA or bank_downtime error reason)
    bank_err_share = by_reason.get("bank_downtime", 0) / total_fail
    has_bank_or_vpa_dt = any(
        d.get("vpa_handle") or d.get("bank") for d in dt["downtimes"]
    )
    if has_bank_or_vpa_dt or bank_err_share >= 0.35:
        if has_bank_or_vpa_dt:
            supporting.append(dt_id)
        if bank_err_share > 0:
            supporting.append(err_id)
        out = InvestigationOutput(
            incident_id=bundle.incident_id,
            cause=CauseLabel.BANK_DEGRADATION,
            confidence=0.85 if has_bank_or_vpa_dt else 0.72,
            supporting_evidence_ids=supporting,
            contradictory_evidence_ids=[],
            unknowns=unknowns,
            recommended_hint="offer_alternative",
            human_review_required=bool(
                not has_bank_or_vpa_dt
                and bank_err_share < 0.50
                and "missing_bank_or_vpa_identifier" in unknowns
            ),
        )
        return _wrap_record(out, tools.tool_calls_used, t0)

    # 5. UPI flow degradation
    upi_flow_share = (
        by_reason.get("upi_switch_unavailable", 0) + by_reason.get("upi_psp_timeout", 0)
    ) / total_fail
    if upi_flow_share >= 0.35 or dt["count"] > 0:
        supporting.append(err_id)
        if dt["count"] > 0:
            supporting.append(dt_id)
        out = InvestigationOutput(
            incident_id=bundle.incident_id,
            cause=CauseLabel.UPI_FLOW_DEGRADATION,
            confidence=0.76,
            supporting_evidence_ids=supporting,
            contradictory_evidence_ids=[],
            unknowns=unknowns,
            recommended_hint="hold_same_route_nudges",
            human_review_required=False,
        )
        return _wrap_record(out, tools.tool_calls_used, t0)

    # 6. Ambiguous / misleading / mixed signals
    out = InvestigationOutput(
        incident_id=bundle.incident_id,
        cause=CauseLabel.UNCLEAR,
        confidence=0.40,
        supporting_evidence_ids=[stats_id, err_id],
        contradictory_evidence_ids=[],
        unknowns=unknowns + ["mixed_or_misleading_error_codes"],
        recommended_hint="escalate_human_review",
        human_review_required=True,
    )
    return _wrap_record(out, tools.tool_calls_used, t0)


def _wrap_record(
    output: InvestigationOutput,
    tool_calls_used: int,
    start_perf: float,
) -> InvestigationRecord:
    elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
    return InvestigationRecord(
        output=output,
        classifier_mode="rules_only",
        model_version=RULES_VERSION,
        prompt_version="none",
        tool_calls_used=tool_calls_used,
        latency_ms=round(elapsed_ms, 3),
        estimated_cost_usd=0.0,
    )
