"""Phase 4 development-seed evaluation: D vs C, ablations, detector metrics, and failure regime."""

from __future__ import annotations

import json
from pathlib import Path

from evaluation.metrics.calculator import summarize_paired_diff
from evaluation.metrics.detector_eval import evaluate_detector_against_ground_truth
from evaluation.policies.incident_provider import DetectedIncidentContextProvider
from evaluation.policies.runner import run_policy_on_dataset
from evaluation.seeds.splits import DEV_SEEDS
from simulator.generators.traffic import generate_simulation


def _collect_policy_summary(runs):
    return {
        "recovered_inr_per_eligible": summarize_paired_diff([r.recovered_inr_per_eligible for r in runs]),
        "recovery_rate": summarize_paired_diff([r.recovery_rate for r in runs]),
        "messages_sent": summarize_paired_diff([float(r.messages_sent) for r in runs]),
        "wasted_nudges": summarize_paired_diff([float(r.wasted_nudges) for r in runs]),
        "unsafe_actions_total": sum(r.unsafe_actions for r in runs),
    }


def main() -> None:
    runs = {k: [] for k in ("A", "B", "C", "D", "D_no_downtime", "D_no_alt")}
    det_evals = []

    for seed in DEV_SEEDS:
        ds = generate_simulation(seed)
        runs["A"].append(run_policy_on_dataset(ds, "A"))
        runs["B"].append(run_policy_on_dataset(ds, "B"))
        runs["C"].append(run_policy_on_dataset(ds, "C"))

        prov_d, sum_d = DetectedIncidentContextProvider.from_dataset(ds)
        runs["D"].append(run_policy_on_dataset(ds, "D", incident_provider=prov_d))
        det_evals.append(evaluate_detector_against_ground_truth(ds, sum_d.incidents))

        prov_no_dt, _ = DetectedIncidentContextProvider.from_dataset(ds, use_downtimes=False)
        runs["D_no_downtime"].append(run_policy_on_dataset(ds, "D", incident_provider=prov_no_dt))

        prov_no_alt, _ = DetectedIncidentContextProvider.from_dataset(ds, allow_alternative=False)
        runs["D_no_alt"].append(run_policy_on_dataset(ds, "D", incident_provider=prov_no_alt))

    d_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D"], runs["C"])
    ]
    d_no_dt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_downtime"], runs["C"])
    ]
    d_no_alt_minus_c = [
        d.recovered_inr_per_eligible - c.recovered_inr_per_eligible
        for d, c in zip(runs["D_no_alt"], runs["C"])
    ]
    wasted_reduction = [
        float(c.wasted_nudges - d.wasted_nudges)
        for d, c in zip(runs["D"], runs["C"])
    ]

    # Failure regime check (where D loses to C on recovery INR):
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
        "detector": {
            "precision": summarize_paired_diff([e.precision for e in det_evals]),
            "recall_all": summarize_paired_diff([e.recall_all for e in det_evals]),
            "recall_detectable": summarize_paired_diff([e.recall_detectable for e in det_evals]),
            "mean_detection_delay_minutes": summarize_paired_diff(delays),
            "false_positives_total": sum(e.false_positives for e in det_evals),
        },
        "policies": {k: _collect_policy_summary(v) for k, v in runs.items()},
        "comparisons": {
            "D_minus_C_inr_per_eligible": summarize_paired_diff(d_minus_c),
            "D_no_downtime_minus_C_inr_per_eligible": summarize_paired_diff(d_no_dt_minus_c),
            "D_no_alt_minus_C_inr_per_eligible": summarize_paired_diff(d_no_alt_minus_c),
            "wasted_nudges_avoided_C_minus_D": summarize_paired_diff(wasted_reduction),
        },
        "failure_regime_D_minus_C_inr": summarize_paired_diff(loss_diffs),
    }

    out_path = Path("evaluation/reports/phase4_dev_report.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
