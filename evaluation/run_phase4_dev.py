"""Phase 4 development-seed evaluation: D variants vs C, ablations, detector metrics, and sensitivity sweeps."""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from evaluation.metrics.calculator import summarize_paired_diff
from evaluation.metrics.detector_eval import evaluate_detector_against_ground_truth
from evaluation.policies.incident_provider import DetectedIncidentContextProvider
from evaluation.policies.runner import run_policy_on_dataset
from evaluation.seeds.splits import DEV_SEEDS
from simulator.generators.traffic import generate_simulation


def _eval_dev_seed(seed: int) -> dict[str, Any]:
    ds = generate_simulation(seed)
    res_a = run_policy_on_dataset(ds, "A")
    res_b = run_policy_on_dataset(ds, "B")
    res_c = run_policy_on_dataset(ds, "C")

    prov_alt, sum_d = DetectedIncidentContextProvider.from_dataset(ds, allow_alternative=True)
    res_d_offer_alt = run_policy_on_dataset(ds, "D", incident_provider=prov_alt)
    det_eval = evaluate_detector_against_ground_truth(ds, sum_d.incidents)

    prov_hold = DetectedIncidentContextProvider(sum_d, allow_alternative=False)
    res_d_hold = run_policy_on_dataset(ds, "D", incident_provider=prov_hold)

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


def _eval_sweep_case(args: tuple[str, dict[str, Any], list[int]]) -> dict[str, Any]:
    label, om_overrides, seeds = args
    diffs_offer_alt = []
    diffs_hold = []
    wasted_diffs_offer_alt = []
    wasted_diffs_hold = []
    for seed in seeds:
        ds_s = generate_simulation(seed, overrides={"outcome_model": om_overrides})
        rc = run_policy_on_dataset(ds_s, "C")
        prov_alt, sum_s = DetectedIncidentContextProvider.from_dataset(ds_s, allow_alternative=True)
        rd_alt = run_policy_on_dataset(ds_s, "D", incident_provider=prov_alt)
        prov_hold = DetectedIncidentContextProvider(sum_s, allow_alternative=False)
        rd_hold = run_policy_on_dataset(ds_s, "D", incident_provider=prov_hold)
        diffs_offer_alt.append(rd_alt.recovered_inr_per_eligible - rc.recovered_inr_per_eligible)
        diffs_hold.append(rd_hold.recovered_inr_per_eligible - rc.recovered_inr_per_eligible)
        wasted_diffs_offer_alt.append(float(rc.wasted_nudges - rd_alt.wasted_nudges))
        wasted_diffs_hold.append(float(rc.wasted_nudges - rd_hold.wasted_nudges))
    return {
        "scenario": label,
        "seeds": seeds,
        "overrides": om_overrides,
        "D_offer_alt_minus_C_inr_per_eligible": summarize_paired_diff(diffs_offer_alt),
        "D_hold_until_resolution_minus_C_inr_per_eligible": summarize_paired_diff(diffs_hold),
        "wasted_nudges_avoided_D_offer_alt": summarize_paired_diff(wasted_diffs_offer_alt),
        "wasted_nudges_avoided_D_hold_until_resolution": summarize_paired_diff(wasted_diffs_hold),
    }


def _collect_policy_summary(runs):
    return {
        "recovered_inr_per_eligible": summarize_paired_diff([r.recovered_inr_per_eligible for r in runs]),
        "recovery_rate": summarize_paired_diff([r.recovery_rate for r in runs]),
        "messages_sent": summarize_paired_diff([float(r.messages_sent) for r in runs]),
        "wasted_nudges": summarize_paired_diff([float(r.wasted_nudges) for r in runs]),
        "unsafe_actions_total": sum(r.unsafe_actions for r in runs),
    }


def main() -> None:
    runs = {k: [] for k in ("A", "B", "C", "D_offer_alt", "D_no_downtime", "D_hold_until_resolution")}
    det_evals = []

    sweep_cases = [
        ("low_alt_accept_0.10", {"alternative_acceptance": 0.10}, DEV_SEEDS),
        ("high_alt_accept_0.80", {"alternative_acceptance": 0.80}, DEV_SEEDS),
        ("fast_decay_1h", {"willingness_half_life_hours": 1.0}, DEV_SEEDS),
        ("slow_decay_24h", {"willingness_half_life_hours": 24.0}, DEV_SEEDS),
        ("severe_degradation_0.05", {"degraded_route_success": 0.05}, DEV_SEEDS),
        ("mild_degradation_0.60", {"degraded_route_success": 0.60}, DEV_SEEDS),
    ]

    with ProcessPoolExecutor() as pool:
        seed_results = list(pool.map(_eval_dev_seed, DEV_SEEDS))
        sweeps = list(pool.map(_eval_sweep_case, sweep_cases))

    for item in seed_results:
        for k in runs:
            runs[k].append(item[k])
        det_evals.append(item["det_eval"])

    d_offer_alt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_offer_alt"], runs["C"])
    ]
    d_no_dt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_downtime"], runs["C"])
    ]
    d_hold_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_hold_until_resolution"], runs["C"])
    ]
    wasted_reduction_alt = [
        float(c.wasted_nudges - d.wasted_nudges)
        for d, c in zip(runs["D_offer_alt"], runs["C"])
    ]
    wasted_reduction_hold = [
        float(c.wasted_nudges - d.wasted_nudges)
        for d, c in zip(runs["D_hold_until_resolution"], runs["C"])
    ]

    # Failure regime check on dev seeds (where D_offer_alt loses to C on recovery INR):
    # low alternative acceptance (0.10), rapid willingness decay (1h half-life), mild degradation (0.55)
    loss_diffs = []
    for seed in DEV_SEEDS[:5]:
        ds_loss = generate_simulation(
            seed,
            overrides={
                "outcome_model": {
                    "alternative_acceptance": 0.10,
                    "willingness_half_life_hours": 1.0,
                    "degraded_route_success": 0.55,
                }
            },
        )
        c_loss = run_policy_on_dataset(ds_loss, "C")
        prov_loss, _ = DetectedIncidentContextProvider.from_dataset(ds_loss)
        d_loss = run_policy_on_dataset(ds_loss, "D", incident_provider=prov_loss)
        loss_diffs.append(d_loss.recovered_inr_per_eligible - c_loss.recovered_inr_per_eligible)

    delays = [e.mean_detection_delay_minutes for e in det_evals if e.mean_detection_delay_minutes is not None]
    report = {
        "seeds": DEV_SEEDS,
        "live_default_policy": "D_hold_until_resolution",
        "detector": {
            "precision": summarize_paired_diff([e.precision for e in det_evals]),
            "recall_all": summarize_paired_diff([e.recall_all for e in det_evals]),
            "recall_detectable": summarize_paired_diff([e.recall_detectable for e in det_evals]),
            "mean_detection_delay_minutes": summarize_paired_diff(delays),
            "false_positives_total": sum(e.false_positives for e in det_evals),
        },
        "policies": {k: _collect_policy_summary(v) for k, v in runs.items()},
        "comparisons": {
            "D_offer_alt_minus_C_inr_per_eligible": summarize_paired_diff(d_offer_alt_minus_c),
            "D_no_downtime_minus_C_inr_per_eligible": summarize_paired_diff(d_no_dt_minus_c),
            "D_hold_until_resolution_minus_C_inr_per_eligible": summarize_paired_diff(d_hold_minus_c),
            "wasted_nudges_avoided_C_minus_D_offer_alt": summarize_paired_diff(wasted_reduction_alt),
            "wasted_nudges_avoided_C_minus_D_hold_until_resolution": summarize_paired_diff(wasted_reduction_hold),
        },
        "parameter_sensitivity_sweeps": sweeps,
        "failure_regime_D_offer_alt_minus_C_inr": summarize_paired_diff(loss_diffs),
    }

    out_path = Path("evaluation/reports/phase4_dev_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
