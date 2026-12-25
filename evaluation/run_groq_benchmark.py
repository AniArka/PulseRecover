"""Head-to-head benchmark: Rules-only vs live Groq LLM on 30 independent hard cases."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from backend.app.investigator.agent import InvestigatorAgent
from backend.app.investigator.groq_client import GroqInvestigatorClient
from evaluation.hard_incidents import build_hard_incident_cases
from evaluation.hard_incidents_v2 import build_hard_incident_cases_v2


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
            })
        confusion.setdefault(true_cause, {})
        confusion[true_cause][pred] = confusion[true_cause].get(pred, 0) + 1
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
    return {
        "name": name,
        "count": n,
        "accuracy": round(correct / n, 4),
        "correct": correct,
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
    suite = sys.argv[1] if len(sys.argv) > 1 else "v2"
    if suite == "v2":
        cases = build_hard_incident_cases_v2()
        bench_name = "hard_incidents_v2_18"
        out_file = "evaluation/reports/groq_vs_rules_v2.json"
    else:
        all_cases = build_hard_incident_cases()
        by_cause: dict[str, list] = {}
        for b, c in all_cases:
            by_cause.setdefault(c, [])
            if len(by_cause[c]) < 3:
                by_cause[c].append((b, c))
        cases = [item for group in by_cause.values() for item in group]
        bench_name = "hard_incidents_18"
        out_file = "evaluation/reports/groq_vs_rules_benchmark.json"

    rules_agent = InvestigatorAgent(llm_client=None)
    rules_res = _eval_agent("rules_only", rules_agent, cases)

    api_key = os.getenv("GROQ_API_KEY", "").strip()
    base_url = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1").strip()
    model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b").strip()

    groq_res = None
    if api_key and "xxxx" not in api_key:
        import httpx

        raw_client = GroqInvestigatorClient(api_key=api_key, base_url=base_url, model=model)

        class RateLimitRetryClient:
            def investigate(self, system_prompt: str, evidence_payload: dict[str, Any]):
                for attempt in range(2):
                    try:
                        return raw_client.investigate(system_prompt, evidence_payload)
                    except httpx.HTTPStatusError as exc:
                        if exc.response.status_code == 429 and attempt == 0:
                            time.sleep(4.0)
                            continue
                        raise

        groq_agent = InvestigatorAgent(llm_client=RateLimitRetryClient())
        groq_res = _eval_agent(f"groq:{model}", groq_agent, cases, delay_seconds=3.5)

    report = {
        "benchmark": bench_name,
        "rules_only": rules_res,
        "live_groq_llm": groq_res,
        "winner": (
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
