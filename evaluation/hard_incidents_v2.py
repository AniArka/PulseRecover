"""New 18-case test set (v2) written to verify the pre-LLM statistical gate and LLM reasoning."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from backend.app.investigator.schemas import CauseLabel
from backend.app.investigator.tools import IncidentEvidenceBundle


def _b(
    idx: int,
    *,
    segment: dict[str, Any],
    w_att: int,
    w_fail: int,
    failures: list[dict[str, Any]],
    downtimes: list[dict[str, Any]] | None = None,
    changes: list[dict[str, Any]] | None = None,
) -> IncidentEvidenceBundle:
    now = datetime(2026, 3, 5, 11, 0, tzinfo=timezone.utc)
    return IncidentEvidenceBundle(
        incident_id=f"v2_inc_{idx:02d}",
        segment=segment,
        window_start=now,
        window_end=now + timedelta(minutes=10),
        window_attempts=w_att,
        window_failures=w_fail,
        baseline_attempts=400,
        baseline_failures=32,  # 8%
        failure_records=failures,
        downtimes=downtimes or [],
        recent_deploy_changes=changes or [],
        affected_order_refs=[{"order_id": f"ord_v2_{idx}_{k}", "status": "unpaid"} for k in range(min(4, w_fail))],
    )


def build_hard_incident_cases_v2() -> list[tuple[IncidentEvidenceBundle, str]]:
    cases: list[tuple[IncidentEvidenceBundle, str]] = []

    # 1-3: bank_degradation (new banks/descriptions)
    cases.append((
        _b(1, segment={"method": "upi", "vpa_handle": "okaxis"}, w_att=44, w_fail=26,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "issuer_unavailable", "error_source": "gateway", "error_description": "Axis Bank CBS host connection reset (91)"}] * 10),
        CauseLabel.BANK_DEGRADATION.value,
    ))
    cases.append((
        _b(2, segment={"method": "netbanking", "bank": "ICIC"}, w_att=30, w_fail=18,
           failures=[{"error_code": "SERVER_ERROR", "error_reason": "upstream_timeout", "error_source": "bank", "error_description": "ICICI corporate/retail netbanking page returning 502"}] * 10,
           downtimes=[{"id": "down_icic_v2", "method": "netbanking", "bank": "ICIC", "status": "started"}]),
        CauseLabel.BANK_DEGRADATION.value,
    ))
    cases.append((
        _b(3, segment={"method": "upi", "vpa_handle": "kotak"}, w_att=52, w_fail=31,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "remitter_failure", "error_source": "unknown", "error_description": "Kotak Mahindra remitter bank CBS down"}] * 12),
        CauseLabel.BANK_DEGRADATION.value,
    ))

    # 4-6: upi_flow_degradation
    cases.append((
        _b(4, segment={"method": "upi", "vpa_handle": "ybl"}, w_att=48, w_fail=27,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "psp_timeout", "error_source": "network", "error_description": "NPCI UPI QR intent handshake timing out"}] * 12),
        CauseLabel.UPI_FLOW_DEGRADATION.value,
    ))
    cases.append((
        _b(5, segment={"method": "upi", "vpa_handle": "oksbi"}, w_att=50, w_fail=28,
           failures=[{"error_code": "SERVER_ERROR", "error_reason": "rail_error", "error_source": "network", "error_description": "NPCI central mapper returning U28 PSP unreachable"}] * 10),
        CauseLabel.UPI_FLOW_DEGRADATION.value,
    ))
    cases.append((
        _b(6, segment={"method": "upi", "vpa_handle": "ibl"}, w_att=36, w_fail=21,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "upi_switch_unavailable", "error_source": "network", "error_description": "UPI collect mandate push delayed"}] * 10),
        CauseLabel.UPI_FLOW_DEGRADATION.value,
    ))

    # 7-9: merchant_integration_error
    cases.append((
        _b(7, segment={"method": "upi", "vpa_handle": "ybl"}, w_att=38, w_fail=20,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "payload_error", "error_source": "unknown", "error_description": "Merchant order amount mismatch (paise vs rupees) after deploy"}] * 10,
           changes=[{"change_id": "deploy_v31", "description": "Checkout v3.1 rolled out"}]),
        CauseLabel.MERCHANT_INTEGRATION_ERROR.value,
    ))
    cases.append((
        _b(8, segment={"method": "upi", "vpa_handle": "oksbi"}, w_att=34, w_fail=19,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "auth_error", "error_source": "unknown", "error_description": "Invalid Razorpay key_id / unauthorized merchant callback"}] * 10),
        CauseLabel.MERCHANT_INTEGRATION_ERROR.value,
    ))
    cases.append((
        _b(9, segment={"method": "upi", "vpa_handle": "ptaxis"}, w_att=42, w_fail=24,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "merchant_config_invalid", "error_source": "merchant", "error_description": "Webhook secret rotation broke checkout session"}] * 10),
        CauseLabel.MERCHANT_INTEGRATION_ERROR.value,
    ))

    # 10-12: customer_side_spike
    cases.append((
        _b(10, segment={"method": "upi", "vpa_handle": "oksbi"}, w_att=46, w_fail=22,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "balance_low", "error_source": "customer", "error_description": "Payer savings account balance insufficient (U16)"}] * 10),
        CauseLabel.CUSTOMER_SIDE_SPIKE.value,
    ))
    cases.append((
        _b(11, segment={"method": "upi", "vpa_handle": "ybl"}, w_att=40, w_fail=18,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "pin_retries_exceeded", "error_source": "customer", "error_description": "Customer entered wrong MPIN / UPI PIN"}] * 10),
        CauseLabel.CUSTOMER_SIDE_SPIKE.value,
    ))
    cases.append((
        _b(12, segment={"method": "upi", "vpa_handle": "ibl"}, w_att=45, w_fail=20,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "insufficient_funds", "error_source": "customer", "error_description": "Customer daily UPI cap or funds exceeded"}] * 10),
        CauseLabel.CUSTOMER_SIDE_SPIKE.value,
    ))

    # 13-15: no_incident (false alarms: small sample or <15pp effect)
    cases.append((
        _b(13, segment={"method": "upi", "vpa_handle": "oksbi"}, w_att=14, w_fail=7,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "bank_downtime", "error_source": "bank", "error_description": "Only 14 observations"}] * 7),
        CauseLabel.NO_INCIDENT.value,
    ))
    cases.append((
        _b(14, segment={"method": "upi", "vpa_handle": "ybl"}, w_att=80, w_fail=15,
           failures=[{"error_code": "SERVER_ERROR", "error_reason": "upi_switch_unavailable", "error_source": "network", "error_description": "18.75% vs 8% baseline (+10.75pp < 15pp)"}] * 15),
        CauseLabel.NO_INCIDENT.value,
    ))
    cases.append((
        _b(15, segment={"method": "upi", "vpa_handle": "ptaxis"}, w_att=18, w_fail=9,
           failures=[{"error_code": "BAD_REQUEST_ERROR", "error_reason": "insufficient_funds", "error_source": "customer", "error_description": "18 observations (<20 min)"}] * 9),
        CauseLabel.NO_INCIDENT.value,
    ))

    # 16-18: unclear (missing VPA/bank + generic errors, or conflicting signals)
    cases.append((
        _b(16, segment={"method": "upi"}, w_att=42, w_fail=21,
           failures=[{"error_code": "GATEWAY_ERROR", "error_reason": "unknown_failure", "error_source": "unknown", "error_description": "No VPA handle or bank code recorded"}] * 10),
        CauseLabel.UNCLEAR.value,
    ))
    cases.append((
        _b(17, segment={"method": "upi", "vpa_handle": "ybl"}, w_att=40, w_fail=20,
           failures=[
               {"error_code": "BAD_REQUEST_ERROR", "error_reason": "invalid_request", "error_source": "merchant", "error_description": "Checkout param error"},
               {"error_code": "GATEWAY_ERROR", "error_reason": "bank_downtime", "error_source": "bank", "error_description": "Bank downtime"},
           ] * 5,
           downtimes=[{"id": "down_v2_17", "method": "upi", "vpa_handle": "ybl", "status": "started"}],
           changes=[{"change_id": "rel_v2_17", "description": "Deploy 4m ago"}]),
        CauseLabel.UNCLEAR.value,
    ))
    cases.append((
        _b(18, segment={"method": "upi"}, w_att=36, w_fail=18,
           failures=[
               {"error_code": "BAD_REQUEST_ERROR", "error_reason": "payment_aborted", "error_source": "unknown", "error_description": "Mixed timeouts and user aborts"},
           ] * 10),
        CauseLabel.UNCLEAR.value,
    ))

    return cases
