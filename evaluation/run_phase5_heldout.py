"""Frozen 30-seed held-out evaluation (HELD_OUT_SEEDS = 101..130) and parameter sweeps."""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from evaluation.metrics.calculator import summarize_paired_diff
from evaluation.metrics.detector_eval import evaluate_detector_against_ground_truth
from evaluation.policies.incident_provider import DetectedIncidentContextProvider
from evaluation.policies.runner import run_policy_on_dataset
from evaluation.seeds.splits import HELD_OUT_SEEDS
from simulator.generators.traffic import generate_simulation


def _eval_single_seed(seed: int) -> dict[str, Any]:
    ds = generate_simulation(seed)
    res_a = run_policy_on_dataset(ds, "A")
    res_b = run_policy_on_dataset(ds, "B")
    res_c = run_policy_on_dataset(ds, "C")

    prov_d, sum_d = DetectedIncidentContextProvider.from_dataset(ds)
    res_d = run_policy_on_dataset(ds, "D", incident_provider=prov_d)
    det_eval = evaluate_detector_against_ground_truth(ds, sum_d.incidents)

    # Reuse identical detection summary for D_no_alt
    prov_no_alt = DetectedIncidentContextProvider(sum_d, allow_alternative=False)
    res_d_no_alt = run_policy_on_dataset(ds, "D", incident_provider=prov_no_alt)

    prov_no_dt, _ = DetectedIncidentContextProvider.from_dataset(ds, use_downtimes=False)
    res_d_no_dt = run_policy_on_dataset(ds, "D", incident_provider=prov_no_dt)

    return {
        "A": res_a,
        "B": res_b,
        "C": res_c,
        "D": res_d,
        "D_no_downtime": res_d_no_dt,
        "D_no_alt": res_d_no_alt,
        "det_eval": det_eval,
    }


def _eval_sweep_case(args: tuple[str, dict[str, Any], list[int]]) -> dict[str, Any]:
    label, om_overrides, seeds = args
    diffs = []
    wasted_diffs = []
    for seed in seeds:
        ds_s = generate_simulation(seed, overrides={"outcome_model": om_overrides})
        rc = run_policy_on_dataset(ds_s, "C")
        prov_s, _ = DetectedIncidentContextProvider.from_dataset(ds_s)
        rd = run_policy_on_dataset(ds_s, "D", incident_provider=prov_s)
        diffs.append(rd.recovered_inr_per_eligible - rc.recovered_inr_per_eligible)
        wasted_diffs.append(float(rc.wasted_nudges - rd.wasted_nudges))
    return {
        "scenario": label,
        "overrides": om_overrides,
        "D_minus_C_inr_per_eligible": summarize_paired_diff(diffs),
        "wasted_nudges_avoided": summarize_paired_diff(wasted_diffs),
    }


def _collect_policy_summary(runs) -> dict[str, Any]:
    return {
        "recovered_inr_per_eligible": summarize_paired_diff([r.recovered_inr_per_eligible for r in runs]),
        "recovery_rate": summarize_paired_diff([r.recovery_rate for r in runs]),
        "messages_per_recovered_order": summarize_paired_diff([r.messages_per_recovered_order for r in runs]),
        "messages_sent": summarize_paired_diff([float(r.messages_sent) for r in runs]),
        "wasted_nudges": summarize_paired_diff([float(r.wasted_nudges) for r in runs]),
        "unsafe_actions_total": sum(r.unsafe_actions for r in runs),
        "duplicate_actions_total": sum(r.duplicate_actions for r in runs),
    }


def main() -> None:
    runs = {k: [] for k in ("A", "B", "C", "D", "D_no_downtime", "D_no_alt")}
    det_evals = []

    sweep_cases = [
        ("low_alt_accept_0.10", {"alternative_acceptance": 0.10}, HELD_OUT_SEEDS[:5]),
        ("high_alt_accept_0.80", {"alternative_acceptance": 0.80}, HELD_OUT_SEEDS[:5]),
        ("fast_decay_1h", {"willingness_half_life_hours": 1.0}, HELD_OUT_SEEDS[:5]),
        ("slow_decay_24h", {"willingness_half_life_hours": 24.0}, HELD_OUT_SEEDS[:5]),
        ("severe_degradation_0.05", {"degraded_route_success": 0.05}, HELD_OUT_SEEDS[:5]),
        ("mild_degradation_0.60", {"degraded_route_success": 0.60}, HELD_OUT_SEEDS[:5]),
    ]

    with ProcessPoolExecutor() as pool:
        seed_results = list(pool.map(_eval_single_seed, HELD_OUT_SEEDS))
        sweeps = list(pool.map(_eval_sweep_case, sweep_cases))

    for item in seed_results:
        for k in runs:
            runs[k].append(item[k])
        det_evals.append(item["det_eval"])

    d_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D"], runs["C"])
    ]
    d_rate_diff = [d.recovery_rate - c.recovery_rate for d, c in zip(runs["D"], runs["C"])]
    d_no_dt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_downtime"], runs["C"])
    ]
    d_no_alt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_alt"], runs["C"])
    ]
    wasted_avoided = [float(c.wasted_nudges - d.wasted_nudges) for d, c in zip(runs["D"], runs["C"])]

    delays = [e.mean_detection_delay_minutes for e in det_evals if e.mean_detection_delay_minutes is not None]
    report = {
        "held_out_seeds": HELD_OUT_SEEDS,
        "frozen_versions": {
            "sim_config": "sim_config_v1",
            "detector": "det_v1.0.0",
            "policy": "v1.0.0",
        },
        "detector": {
            "precision": summarize_paired_diff([e.precision for e in det_evals]),
            "recall_all": summarize_paired_diff([e.recall_all for e in det_evals]),
            "recall_detectable": summarize_paired_diff([e.recall_detectable for e in det_evals]),
            "mean_detection_delay_minutes": summarize_paired_diff(delays),
            "false_positives_total": sum(e.false_positives for e in det_evals),
        },
        "policies": {k: _collect_policy_summary(v) for k, v in runs.items()},
        "primary_comparison": {
            "D_minus_C_inr_per_eligible": summarize_paired_diff(d_minus_c),
            "D_minus_C_recovery_rate": summarize_paired_diff(d_rate_diff),
            "D_no_downtime_minus_C_inr_per_eligible": summarize_paired_diff(d_no_dt_minus_c),
            "D_no_alt_minus_C_inr_per_eligible": summarize_paired_diff(d_no_alt_minus_c),
            "wasted_nudges_avoided_C_minus_D": summarize_paired_diff(wasted_avoided),
        },
        "parameter_sensitivity_sweeps": sweeps,
    }

    out_path = Path("evaluation/reports/phase5_heldout_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["primary_comparison"], indent=2))
    print("Detector:", json.dumps(report["detector"], indent=2))
    print("Sweeps:", json.dumps(sweeps, indent=2))


if __name__ == "__main__":
    main()
