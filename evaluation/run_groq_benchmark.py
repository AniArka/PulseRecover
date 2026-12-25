"""Head-to-head investigator benchmark with false-incident, missed-incident, and abstention metrics."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from backend.app.investigator.agent import InvestigatorAgent
from backend.app.investigator.groq_client import GroqInvestigatorClient
from backend.app.investigator.schemas import CauseLabel
from evaluation.hard_incidents import build_hard_incident_cases
from evaluation.hard_incidents_v2 import build_hard_incident_cases_v2
from evaluation.hard_incidents_v3 import build_hard_incident_cases_v3

ACTIVE_CAUSES = {
    CauseLabel.BANK_DEGRADATION.value,
    CauseLabel.UPI_FLOW_DEGRADATION.value,
    CauseLabel.MERCHANT_INTEGRATION_ERROR.value,
    CauseLabel.CUSTOMER_SIDE_SPIKE.value,
}
ALL_CAUSES = [c.value for c in CauseLabel]


def _eval_agent(name: str, agent: InvestigatorAgent, cases, delay_seconds: float = 0.0) -> dict[str, Any]:
    correct = 0
    confusion: dict[str, dict[str, int]] = {}
    valid_ev = 0
    unsupported = 0
    fallbacks = 0
    fallback_reasons: dict[str, int] = {}
    tool_calls: list[int] = []
    latencies: list[float] = []
    costs: list[float] = []
    failures_detail: list[dict[str, str]] = []

    no_incident_total = 0
    false_incident_declarations = 0
    no_incident_correct = 0

    active_total = 0
    missed_incidents = 0
    active_detected = 0

    unclear_total = 0
    unclear_label_correct = 0
    unclear_safe_abstentions = 0
    non_unclear_total = 0
    unnecessary_abstentions = 0

    for idx, (bundle, true_cause) in enumerate(cases):
        if delay_seconds > 0 and idx > 0:
            time.sleep(delay_seconds)
        rec = agent.investigate(bundle)
        if delay_seconds > 0:
            print(f"[{idx+1}/{len(cases)}] {bundle.incident_id}: true={true_cause} pred={rec.output.cause.value} mode={rec.classifier_mode}", flush=True)
        pred = rec.output.cause.value
        if pred == true_cause:
            correct += 1
        else:
            failures_detail.append({
                "incident_id": bundle.incident_id,
                "true_cause": true_cause,
                "predicted": pred,
                "mode": rec.classifier_mode,
                "human_review_required": str(rec.output.human_review_required),
            })
        confusion.setdefault(true_cause, {})
        confusion[true_cause][pred] = confusion[true_cause].get(pred, 0) + 1

        if true_cause == CauseLabel.NO_INCIDENT.value:
            no_incident_total += 1
            if pred == CauseLabel.NO_INCIDENT.value:
                no_incident_correct += 1
            elif pred in ACTIVE_CAUSES:
                false_incident_declarations += 1
        elif true_cause in ACTIVE_CAUSES:
            active_total += 1
            if pred == CauseLabel.NO_INCIDENT.value:
                missed_incidents += 1
            elif pred in ACTIVE_CAUSES:
                active_detected += 1

        if true_cause == CauseLabel.UNCLEAR.value:
            unclear_total += 1
            if pred == CauseLabel.UNCLEAR.value:
                unclear_label_correct += 1
            if pred == CauseLabel.UNCLEAR.value or rec.output.human_review_required:
                unclear_safe_abstentions += 1
        else:
            non_unclear_total += 1
            if pred == CauseLabel.UNCLEAR.value:
                unnecessary_abstentions += 1

        if rec.evidence_valid:
            valid_ev += 1
        if rec.unsupported_claim_detected:
            unsupported += 1
        if rec.classifier_mode == "rules_fallback":
            fallbacks += 1
            r_key = rec.fallback_reason or "unknown"
            fallback_reasons[r_key] = fallback_reasons.get(r_key, 0) + 1
        tool_calls.append(rec.tool_calls_used)
        latencies.append(rec.latency_ms)
        costs.append(rec.estimated_cost_usd)

    n = len(cases)
    per_class_recall: dict[str, float] = {}
    for cause in ALL_CAUSES:
        row = confusion.get(cause, {})
        row_total = sum(row.values())
        if row_total > 0:
            per_class_recall[cause] = round(row.get(cause, 0) / row_total, 4)

    unclear_recall = (unclear_label_correct / unclear_total) if unclear_total else 1.0
    return {
        "name": name,
        "count": n,
        "accuracy": round(correct / n, 4),
        "correct": correct,
        "per_class_recall": per_class_recall,
        "false_incident_declarations": false_incident_declarations,
        "no_incident_count": no_incident_total,
        "false_incident_declaration_rate": round(false_incident_declarations / no_incident_total, 4) if no_incident_total else 0.0,
        "no_incident_specificity": round(no_incident_correct / no_incident_total, 4) if no_incident_total else 1.0,
        "missed_incidents": missed_incidents,
        "active_incident_count": active_total,
        "missed_incident_rate": round(missed_incidents / active_total, 4) if active_total else 0.0,
        "active_incident_detection_rate": round(active_detected / active_total, 4) if active_total else 1.0,
        "unclear_count": unclear_total,
        "unclear_abstention_recall": round(unclear_recall, 4),
        "unclear_human_review_recall": round(unclear_safe_abstentions / unclear_total, 4) if unclear_total else 1.0,
        "failure_to_abstain_rate": round(1.0 - unclear_recall, 4),
        "unnecessary_abstention_rate": round(unnecessary_abstentions / non_unclear_total, 4) if non_unclear_total else 0.0,
        "evidence_validity_rate": round(valid_ev / n, 4),
        "unsupported_claim_caught_rate": round(unsupported / n, 4),
        "fallback_rate": round(fallbacks / n, 4),
        "fallback_reasons": fallback_reasons,
        "mean_tool_calls": round(sum(tool_calls) / n, 2),
        "mean_latency_ms": round(sum(latencies) / n, 2),
        "total_cost_usd": round(sum(costs), 6),
        "confusion_matrix": confusion,
        "misclassified": failures_detail,
    }


def main() -> None:
    import sys

    load_dotenv()
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    flags = {a for a in sys.argv[1:] if a.startswith("--")}
    suite = args[0] if args else "v3"
    rules_only_flag = "--rules-only" in flags

    if suite == "v3":
        cases = build_hard_incident_cases_v3()
        bench_name = "hard_incidents_v3_60"
        provenance = "60-case balanced stress suite (10 per class), constructed offline; not external production annotations"
        out_file = "evaluation/reports/groq_vs_rules_v3.json"
        delay_seconds = 2.0
    elif suite == "v2":
        cases = build_hard_incident_cases_v2()
        bench_name = "hard_incidents_v2_18"
        provenance = "18-case author-written suite"
        out_file = "evaluation/reports/groq_vs_rules_v2.json"
        delay_seconds = 3.5
    else:
        all_cases = build_hard_incident_cases()
        by_cause: dict[str, list] = {}
        for b, c in all_cases:
            by_cause.setdefault(c, [])
            if len(by_cause[c]) < 3:
                by_cause[c].append((b, c))
        cases = [item for group in by_cause.values() for item in group]
        bench_name = "hard_incidents_18"
        provenance = "18-case author-written suite (subset)"
        out_file = "evaluation/reports/groq_vs_rules_benchmark.json"
        delay_seconds = 3.5

    rules_agent = InvestigatorAgent(llm_client=None)
    rules_res = _eval_agent("rules_only", rules_agent, cases)

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    base_url = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip()
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()

    groq_res = None
    groq_status = "skipped_rules_only_flag" if rules_only_flag else "skipped_no_api_key"
    if not rules_only_flag and api_key and "xxxx" not in api_key:
        import httpx

        raw_client = GroqInvestigatorClient(api_key=api_key, base_url=base_url, model=model)

        class RateLimitRetryClient:
            def investigate(self, system_prompt: str, evidence_payload: dict[str, Any]):
                for attempt in range(3):
                    try:
                        return raw_client.investigate(system_prompt, evidence_payload)
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code == 429 and attempt < 2:
                            time.sleep(5.0 * (attempt + 1))
                            continue
                        raise

        groq_agent = InvestigatorAgent(llm_client=RateLimitRetryClient())
        groq_res = _eval_agent(f"groq:{model}", groq_agent, cases, delay_seconds=delay_seconds)
        groq_status = "completed"

    report = {
        "benchmark": bench_name,
        "provenance": provenance,
        "groq_status": groq_status,
        "rules_only": rules_res,
        "live_groq_llm": groq_res,
        "winner_by_accuracy": (
            "rules_only"
            if groq_res is None or rules_res["accuracy"] > groq_res["accuracy"]
            else (
                "tie"
                if rules_res["accuracy"] == groq_res["accuracy"]
                else f"groq:{model}"
            )
        ),
    }

    out_path = Path(out_file)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
