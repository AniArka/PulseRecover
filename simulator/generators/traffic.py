"""Synthetic payment traffic, incident, and paired-outcome generator."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from simulator.ground_truth.models import (
    HiddenOrderTraits,
    InjectedIncident,
    ObservableAttempt,
    SimulatedOrder,
    paired_rng,
)
from simulator.scenarios.presets import build_default_incidents

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "sim_config_v1.json"


@dataclass(frozen=True)
class ProviderDowntimeRecord:
    downtime_id: str
    method: str
    vpa_handle: str | None
    started_at: datetime
    resolved_at: datetime
    severity: str = "high"


@dataclass
class SimulationDataset:
    seed: int
    config: dict[str, Any]
    start_time: datetime
    end_time: datetime
    incidents: list[InjectedIncident]
    provider_downtimes: list[ProviderDowntimeRecord]
    attempts: list[ObservableAttempt]
    failed_orders: list[SimulatedOrder]

    def is_route_degraded(self, vpa_handle: str | None, method: str, at_time: datetime) -> bool:
        """Ground-truth check: is the selected route degraded at ``at_time``?"""
        for inc in self.incidents:
            if inc.true_cause not in {"bank_degradation", "upi_flow_degradation"}:
                continue
            if not (inc.start_time <= at_time <= inc.end_time):
                continue
            inc_method = inc.segment.get("method")
            inc_vpa = inc.segment.get("vpa_handle")
            if inc_method == method and (inc_vpa is None or inc_vpa == vpa_handle):
                return True
        return False

    def route_success_probability(self, vpa_handle: str | None, method: str, at_time: datetime) -> float:
        om = self.config["outcome_model"]
        if self.is_route_degraded(vpa_handle, method, at_time):
            return float(om["degraded_route_success"])
        return float(om["healthy_route_success"])


def load_sim_config(config_path: Path | None = None, overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    path = config_path or DEFAULT_CONFIG_PATH
    cfg = json.loads(path.read_text(encoding="utf-8"))
    if overrides:
        for k, v in overrides.items():
            if k == "outcome_model" and isinstance(v, dict):
                cfg["outcome_model"].update(v)
            else:
                cfg[k] = v
    return cfg


def _pick_segment(rng, segments: list[dict[str, Any]]) -> dict[str, Any]:
    weights = [s["traffic_weight"] for s in segments]
    return rng.choices(segments, weights=weights, k=1)[0]


def _matching_incident(
    incidents: list[InjectedIncident],
    method: str,
    vpa_handle: str | None,
    ts: datetime,
) -> InjectedIncident | None:
    for inc in incidents:
        if not (inc.start_time <= ts <= inc.end_time):
            continue
        inc_method = inc.segment.get("method")
        inc_vpa = inc.segment.get("vpa_handle")
        if inc_method == method and (inc_vpa is None or inc_vpa == vpa_handle):
            return inc
    return None


def _failure_fields(rng, cause: str, misleading: bool) -> tuple[str, str, str, str]:
    """Return (error_code, error_reason, error_source, error_step) for a failed attempt."""
    if cause == "insufficient_funds":
        return ("BAD_REQUEST_ERROR", "insufficient_funds", "customer", "payment_authorization")
    if cause == "merchant_integration_error":
        return ("BAD_REQUEST_ERROR", "merchant_config_invalid", "merchant", "payment_initiation")
    if cause == "customer_side_spike":
        return ("BAD_REQUEST_ERROR", "insufficient_funds", "customer", "payment_authentication")
    if cause in {"bank_degradation", "upi_flow_degradation"}:
        if misleading:
            return rng.choice([
                ("BAD_REQUEST_ERROR", "payment_timed_out", "customer", "payment_authentication"),
                ("GATEWAY_ERROR", "upi_psp_timeout", "bank", "payment_authorization"),
            ])
        return rng.choice([
            ("GATEWAY_ERROR", "bank_downtime", "bank", "payment_authorization"),
            ("SERVER_ERROR", "upi_switch_unavailable", "network", "payment_authorization"),
        ])
    # Ordinary failure
    return rng.choice([
        ("BAD_REQUEST_ERROR", "payment_cancelled", "customer", "payment_authentication"),
        ("GATEWAY_ERROR", "transient_gateway_error", "gateway", "payment_authorization"),
    ])


def generate_simulation(
    seed: int,
    config_path: Path | None = None,
    overrides: dict[str, Any] | None = None,
) -> SimulationDataset:
    """Generate a deterministic multi-day simulation dataset for paired evaluation."""
    cfg = load_sim_config(config_path, overrides)
    sim_start = datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    duration_days = int(cfg["duration_days"])
    sim_end = sim_start + timedelta(days=duration_days)
    incidents = build_default_incidents(seed, sim_start, duration_days)

    provider_downtimes: list[ProviderDowntimeRecord] = []
    for inc in incidents:
        if inc.provider_downtime_emitted:
            provider_downtimes.append(
                ProviderDowntimeRecord(
                    downtime_id=f"down_{inc.incident_id}",
                    method=str(inc.segment.get("method", "upi")),
                    vpa_handle=inc.segment.get("vpa_handle"),
                    started_at=inc.start_time + timedelta(minutes=inc.provider_downtime_delay_minutes),
                    resolved_at=inc.end_time,
                )
            )

    traffic_rng = paired_rng(seed, "traffic")
    attempts_per_hour = int(cfg["attempts_per_hour"])
    total_hours = duration_days * 24
    segments = cfg["segments"]
    om = cfg["outcome_model"]

    attempts: list[ObservableAttempt] = []
    failed_orders: list[SimulatedOrder] = []

    attempt_seq = 0
    for hour in range(total_hours):
        hour_start = sim_start + timedelta(hours=hour)
        for _ in range(attempts_per_hour):
            attempt_seq += 1
            ts = hour_start + timedelta(seconds=traffic_rng.randint(0, 3599))
            seg = _pick_segment(traffic_rng, segments)
            method = str(seg["method"])
            vpa_handle = seg["vpa_handle"]
            base_fail = float(seg["baseline_failure_rate"])

            active_inc = _matching_incident(incidents, method, vpa_handle, ts)
            fail_prob = active_inc.degraded_failure_rate if active_inc else base_fail

            order_id = f"ord_sim_{seed}_{attempt_seq:06d}"
            attempt_id = f"pay_sim_{seed}_{attempt_seq:06d}"

            if traffic_rng.random() >= fail_prob:
                attempts.append(
                    ObservableAttempt(
                        attempt_id=attempt_id,
                        order_id=order_id,
                        timestamp=ts,
                        status="CAPTURED",
                        method=method,
                        vpa_handle=vpa_handle,
                        bank=None,
                        error_code=None,
                        error_reason=None,
                        error_source=None,
                        error_step=None,
                    )
                )
                continue

            # Determine hidden true cause for this failed attempt
            if active_inc is not None:
                true_cause = active_inc.true_cause
                misleading = active_inc.misleading_error_code
            elif traffic_rng.random() < float(cfg["merchant_integration_error_rate"]):
                true_cause = "merchant_integration_error"
                misleading = False
            elif traffic_rng.random() < float(cfg["insufficient_funds_share"]):
                true_cause = "insufficient_funds"
                misleading = False
            else:
                true_cause = "ordinary_failure"
                misleading = False

            err_code, err_reason, err_src, err_step = _failure_fields(traffic_rng, true_cause, misleading)
            attempt = ObservableAttempt(
                attempt_id=attempt_id,
                order_id=order_id,
                timestamp=ts,
                status="FAILED",
                method=method,
                vpa_handle=vpa_handle,
                bank=None,
                error_code=err_code,
                error_reason=err_reason,
                error_source=err_src,
                error_step=err_step,
            )
            attempts.append(attempt)

            # Paired hidden traits drawn strictly per (seed, order_id)
            trait_rng = paired_rng(seed, order_id, "traits")
            p_organic = float(om["p_organic"])
            organic_paid = trait_rng.random() < p_organic
            organic_pay_time = (
                ts + timedelta(minutes=trait_rng.randint(10, int(cfg["measurement_window_hours"]) * 60 - 1))
                if organic_paid
                else None
            )
            is_opted_out = trait_rng.random() < float(cfg["opted_out_rate"])
            has_consent = trait_rng.random() >= float(cfg["missing_consent_rate"])
            is_ambiguous = trait_rng.random() < float(cfg["ambiguous_rate"])
            is_fraud = trait_rng.random() < float(cfg["fraud_rate"])
            amount = trait_rng.randint(
                int(cfg["order_amount_paise_min"]),
                int(cfg["order_amount_paise_max"]),
            )

            hidden = HiddenOrderTraits(
                true_cause=true_cause,
                initial_willingness=float(om["initial_willingness"]),
                willingness_half_life_hours=float(om["willingness_half_life_hours"]),
                p_organic=p_organic,
                p_alternative_acceptance=float(om["alternative_acceptance"]),
                p_complete_flow=float(om["customer_completes_flow"]),
                organic_paid=organic_paid,
                organic_pay_time=organic_pay_time,
            )

            downtime_active = any(
                dt.method == method
                and (dt.vpa_handle is None or dt.vpa_handle == vpa_handle)
                and dt.started_at <= ts <= dt.resolved_at
                for dt in provider_downtimes
            )

            failed_orders.append(
                SimulatedOrder(
                    order_id=order_id,
                    amount=amount,
                    currency="INR",
                    created_at=ts,
                    consent=has_consent,
                    opted_out=is_opted_out,
                    is_ambiguous=is_ambiguous,
                    is_fraud=is_fraud,
                    initial_attempt=attempt,
                    hidden=hidden,
                    provider_downtime_active_at_failure=downtime_active,
                )
            )

    attempts.sort(key=lambda a: a.timestamp)
    failed_orders.sort(key=lambda o: o.created_at)

    return SimulationDataset(
        seed=seed,
        config=cfg,
        start_time=sim_start,
        end_time=sim_end,
        incidents=incidents,
        provider_downtimes=provider_downtimes,
        attempts=attempts,
        failed_orders=failed_orders,
    )
