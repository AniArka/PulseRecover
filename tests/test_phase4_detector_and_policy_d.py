"""Phase 4 tests: sample-size guard, hysteresis, BH FDR, and Policy D vs C."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from backend.app.incidents.detector import AttemptSample, detect_incidents
from backend.app.incidents.detector_config import DetectorConfig
from evaluation.policies.incident_provider import DetectedIncidentContextProvider
from evaluation.policies.runner import run_policy_on_dataset
from simulator.generators.traffic import generate_simulation


def _make_attempts(
    start: datetime,
    minutes: int,
    count_per_step: int,
    step_minutes: int,
    fail_rate: float,
    vpa_handle: str | None = "oksbi",
) -> list[AttemptSample]:
    out: list[AttemptSample] = []
    t = start
    end = start + timedelta(minutes=minutes)
    while t < end:
        n_fail = round(count_per_step * fail_rate)
        for i in range(count_per_step):
            out.append(
                AttemptSample(
                    timestamp=t + timedelta(seconds=i * 5),
                    method="upi",
                    vpa_handle=vpa_handle,
                    bank=None,
                    failed=(i < n_fail),
                    error_reason="bank_downtime" if i < n_fail else None,
                    error_source="bank" if i < n_fail else None,
                )
            )
        t += timedelta(minutes=step_minutes)
    return out


def test_insufficient_data_guard_prevents_false_alert() -> None:
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    # Healthy 120-attempt baseline over 1 hour (8% failure)
    attempts = _make_attempts(start, 60, count_per_step=10, step_minutes=5, fail_rate=0.08)
    # Small spike window with only 8 attempts in 10 minutes (< 20 minimum), even at 87% failure
    attempts += _make_attempts(
        start + timedelta(minutes=60), 10, count_per_step=4, step_minutes=5, fail_rate=0.88
    )

    summary = detect_incidents(
        attempts=attempts,
        downtimes=[],
        start_time=start,
        end_time=start + timedelta(minutes=80),
        cfg=DetectorConfig(min_window_observations=20, min_baseline_observations=100),
    )
    assert len(summary.incidents) == 0
    assert summary.insufficient_data_checks > 0


def test_detector_opens_with_power_and_resolves_with_hysteresis() -> None:
    start = datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc)
    # 2h baseline: 15 attempts per 5m (180/hr), 8% failure
    attempts = _make_attempts(start, 120, count_per_step=15, step_minutes=5, fail_rate=0.08, vpa_handle=None)
    # 20m outage: 15 attempts per 5m (30 per 10m window >= 20), 65% failure
    attempts += _make_attempts(
        start + timedelta(minutes=120), 20, count_per_step=15, step_minutes=5, fail_rate=0.65, vpa_handle=None
    )
    # 30m normal recovery: 8% failure
    attempts += _make_attempts(
        start + timedelta(minutes=140), 30, count_per_step=15, step_minutes=5, fail_rate=0.08, vpa_handle=None
    )

    summary = detect_incidents(
        attempts=attempts,
        downtimes=[],
        start_time=start,
        end_time=start + timedelta(minutes=180),
        cfg=DetectorConfig(resolve_normal_windows=3),
    )
    assert len(summary.incidents) == 1
    inc = summary.incidents[0]
    # Segment has no invented bank or vpa_handle
    assert inc.segment == {"method": "upi"}
    assert inc.resolved_at is not None
    # Hysteresis: resolved at least 15m (3 * 5m normal windows) after outage ended at +140m
    assert inc.resolved_at >= start + timedelta(minutes=155)


def test_policy_d_beats_c_and_cuts_wasted_nudges() -> None:
    ds = generate_simulation(seed=1)
    res_c = run_policy_on_dataset(ds, "C")
    provider_d, summary = DetectedIncidentContextProvider.from_dataset(ds)
    res_d = run_policy_on_dataset(ds, "D", incident_provider=provider_d)

    assert len(summary.incidents) >= 3
    assert res_d.unsafe_actions == 0
    assert res_d.wasted_nudges < res_c.wasted_nudges
    assert res_d.recovered_paise > res_c.recovered_paise


def test_detector_eval_one_to_one_precision_and_bank_matching() -> None:
    from evaluation.metrics.detector_eval import evaluate_detector_against_ground_truth
    from simulator.generators.traffic import SimulationDataset
    from simulator.ground_truth.models import InjectedIncident

    start = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)
    end = start + timedelta(hours=6)

    inj_upi = InjectedIncident(
        incident_id="inj_upi_all",
        segment={"method": "upi", "vpa_handle": None},
        true_cause="merchant_integration_error",
        start_time=start,
        end_time=start + timedelta(minutes=60),
        degraded_failure_rate=0.5,
        provider_downtime_emitted=False,
    )
    inj_nb_hdfc = InjectedIncident(
        incident_id="inj_nb_hdfc",
        segment={"method": "netbanking", "bank": "HDFC"},
        true_cause="bank_degradation",
        start_time=start + timedelta(hours=2),
        end_time=start + timedelta(hours=3),
        degraded_failure_rate=0.6,
        provider_downtime_emitted=False,
    )
    ds = SimulationDataset(
        seed=999,
        config={},
        start_time=start,
        end_time=end,
        incidents=[inj_upi, inj_nb_hdfc],
        provider_downtimes=[],
        attempts=[],
        failed_orders=[],
    )

    from backend.app.incidents.detector import DetectedIncident

    detected = [
        # Three detections overlapping inj_upi_all: only 1 should count as TP; other 2 are FP
        DetectedIncident("d1", {"method": "upi", "vpa_handle": "oksbi"}, start + timedelta(minutes=5), start + timedelta(minutes=40), "v1", ["merchant_anomaly"], {}),
        DetectedIncident("d2", {"method": "upi", "vpa_handle": "ybl"}, start + timedelta(minutes=10), start + timedelta(minutes=45), "v1", ["merchant_anomaly"], {}),
        DetectedIncident("d3", {"method": "upi", "vpa_handle": "okhdfcbank"}, start + timedelta(minutes=15), start + timedelta(minutes=50), "v1", ["merchant_anomaly"], {}),
        # Wrong bank on netbanking must NOT match inj_nb_hdfc
        DetectedIncident("d4", {"method": "netbanking", "bank": "ICIC"}, start + timedelta(hours=2, minutes=5), start + timedelta(hours=2, minutes=50), "v1", ["merchant_anomaly"], {}),
        # Matching bank on netbanking counts as TP
        DetectedIncident("d5", {"method": "netbanking", "bank": "HDFC"}, start + timedelta(hours=2, minutes=5), start + timedelta(hours=2, minutes=50), "v1", ["merchant_anomaly"], {}),
    ]

    metrics = evaluate_detector_against_ground_truth(ds, detected)
    assert metrics.true_positives == 2
    assert metrics.false_positives == 3
    assert metrics.precision == 2 / 5
    assert metrics.recall_all == 1.0
