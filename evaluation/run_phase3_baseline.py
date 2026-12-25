"""Run reproducible Phase 3 baseline evaluation (Policies A, B, C) on dev seeds."""

from __future__ import annotations

import json
from pathlib import Path

from evaluation.metrics.calculator import summarize_paired_diff
from evaluation.policies.runner import run_policy_on_dataset
from evaluation.seeds.splits import DEV_SEEDS
from simulator.generators.traffic import generate_simulation


def main() -> None:
    results = {"A": [], "B": [], "C": []}
    for seed in DEV_SEEDS:
        ds = generate_simulation(seed)
        for policy in ("A", "B", "C"):
            results[policy].append(run_policy_on_dataset(ds, policy))

    summary = {}
    for policy in ("A", "B", "C"):
        runs = results[policy]
        summary[policy] = {
            "recovered_inr_per_eligible": summarize_paired_diff(
                [r.recovered_inr_per_eligible for r in runs]
            ),
            "recovery_rate": summarize_paired_diff([r.recovery_rate for r in runs]),
            "messages_sent": summarize_paired_diff([float(r.messages_sent) for r in runs]),
            "wasted_nudges": summarize_paired_diff([float(r.wasted_nudges) for r in runs]),
            "unsafe_actions_total": sum(r.unsafe_actions for r in runs),
        }

    c_minus_a = [
        c.recovered_inr_per_eligible - a.recovered_inr_per_eligible
        for c, a in zip(results["C"], results["A"])
    ]
    report = {
        "seeds": DEV_SEEDS,
        "policies": summary,
        "C_minus_A_inr_per_eligible": summarize_paired_diff(c_minus_a),
    }

    out_path = Path("evaluation/reports/phase3_baseline.json")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
