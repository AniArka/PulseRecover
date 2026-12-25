"""Frozen 30-seed held-out evaluation (HELD_OUT_SEEDS = 101..130) without tuning or sweeps."""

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

    prov_d_alt, sum_d = DetectedIncidentContextProvider.from_dataset(ds, allow_alternative=True)
    res_d_offer_alt = run_policy_on_dataset(ds, "D", incident_provider=prov_d_alt)
    det_eval = evaluate_detector_against_ground_truth(ds, sum_d.incidents)

    # Reuse identical detection summary for D_hold_until_resolution (closest to live executor default)
    prov_d_hold = DetectedIncidentContextProvider(sum_d, allow_alternative=False)
    res_d_hold = run_policy_on_dataset(ds, "D", incident_provider=prov_d_hold)

    prov_no_dt, _ = DetectedIncidentContextProvider.from_dataset(ds, use_downtimes=False)
    res_d_no_dt = run_policy_on_dataset(ds, "D", incident_provider=prov_no_dt)

    return {
        "A": res_a,
        "B": res_b,
        "C": res_c,
        "D_offer_alt": res_d_offer_alt,
        "D_no_downtime": res_d_no_dt,
        "D_hold_until_resolution": res_d_hold,
        "det_eval": det_eval,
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
    runs = {k: [] for k in ("A", "B", "C", "D_offer_alt", "D_no_downtime", "D_hold_until_resolution")}
    det_evals = []

    with ProcessPoolExecutor() as pool:
        seed_results = list(pool.map(_eval_single_seed, HELD_OUT_SEEDS))

    for item in seed_results:
        for k in runs:
            runs[k].append(item[k])
        det_evals.append(item["det_eval"])

    d_offer_alt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_offer_alt"], runs["C"])
    ]
    d_offer_alt_rate_diff = [d.recovery_rate - c.recovery_rate for d, c in zip(runs["D_offer_alt"], runs["C"])]
    d_no_dt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_downtime"], runs["C"])
    ]
    d_hold_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_hold_until_resolution"], runs["C"])
    ]
    d_hold_rate_diff = [
        d.recovery_rate - c.recovery_rate
        for d, c in zip(runs["D_hold_until_resolution"], runs["C"])
    ]
    wasted_avoided_alt = [float(c.wasted_nudges - d.wasted_nudges) for d, c in zip(runs["D_offer_alt"], runs["C"])]
    wasted_avoided_hold = [
        float(c.wasted_nudges - d.wasted_nudges)
        for d, c in zip(runs["D_hold_until_resolution"], runs["C"])
    ]

    delays = [e.mean_detection_delay_minutes for e in det_evals if e.mean_detection_delay_minutes is not None]
    report = {
        "held_out_seeds": HELD_OUT_SEEDS,
        "live_default_policy": "D_hold_until_resolution",
        "sensitivity_sweeps_location": "evaluation/reports/phase4_dev_report.json (DEV_SEEDS 1..10; held-out seeds kept frozen)",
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
            "D_hold_until_resolution_minus_C_inr_per_eligible": summarize_paired_diff(d_hold_minus_c),
            "D_hold_until_resolution_minus_C_recovery_rate": summarize_paired_diff(d_hold_rate_diff),
            "D_offer_alt_minus_C_inr_per_eligible": summarize_paired_diff(d_offer_alt_minus_c),
            "D_offer_alt_minus_C_recovery_rate": summarize_paired_diff(d_offer_alt_rate_diff),
            "D_no_downtime_minus_C_inr_per_eligible": summarize_paired_diff(d_no_dt_minus_c),
            "wasted_nudges_avoided_C_minus_D_hold_until_resolution": summarize_paired_diff(wasted_avoided_hold),
            "wasted_nudges_avoided_C_minus_D_offer_alt": summarize_paired_diff(wasted_avoided_alt),
        },
    }

    out_path = Path("evaluation/reports/phase5_heldout_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["primary_comparison"], indent=2))
    print("Detector:", json.dumps(report["detector"], indent=2))


if __name__ == "__main__":
    main()
