"""Offline unit tests for GroqInvestigatorClient and provider selection."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx

from backend.app.api.routes import get_investigator_agent
from backend.app.config import Settings
from backend.app.investigator.agent import InvestigatorAgent
from backend.app.investigator.groq_client import GroqInvestigatorClient
from backend.app.investigator.schemas import CauseLabel
from backend.app.investigator.tools import IncidentEvidenceBundle


def _bundle() -> IncidentEvidenceBundle:
    now = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
    return IncidentEvidenceBundle(
        incident_id="inc_groq_001",
        segment={"method": "upi", "vpa_handle": "oksbi"},
        window_start=now,
        window_end=now + timedelta(minutes=10),
        window_attempts=40,
        window_failures=26,
        baseline_attempts=300,
        baseline_failures=24,
        failure_records=[
            {"error_code": "GATEWAY_ERROR", "error_reason": "bank_downtime", "error_source": "bank"}
        ],
        downtimes=[{"id": "down_1", "method": "upi", "vpa_handle": "oksbi", "status": "started"}],
        recent_deploy_changes=[],
        affected_order_refs=[{"order_id": "ord_1", "status": "unpaid"}],
    )


def test_get_investigator_agent_provider_selection() -> None:
    rules_agent = get_investigator_agent(Settings(ai_provider="rules", groq_api_key=""))
    assert rules_agent.llm_client is None

    groq_agent = get_investigator_agent(
        Settings(ai_provider="groq", groq_api_key="gsk_fake_test_key", groq_model="openai/gpt-oss-120b")
    )
    assert isinstance(groq_agent.llm_client, GroqInvestigatorClient)


def test_groq_client_parses_valid_response_with_fences(monkeypatch) -> None:
    def fake_post(self, url, headers=None, json=None):
        assert headers["Authorization"] == "Bearer gsk_fake_test_key"
        content = (
            "```json\n"
            + __import__("json").dumps(
                {
                    "incident_id": "inc_groq_001",
                    "cause": "bank_degradation",
                    "confidence": 0.91,
                    "supporting_evidence_ids": [
                        "ev_inc_groq_001_stats",
                        "ev_inc_groq_001_downtimes",
                    ],
                    "contradictory_evidence_ids": [],
                    "unknowns": [],
                    "recommended_hint": "offer_alternative",
                    "human_review_required": False,
                }
            )
            + "\n```"
        )
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-oss-120b",
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 200, "completion_tokens": 80},
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    client = GroqInvestigatorClient(api_key="gsk_fake_test_key", model="openai/gpt-oss-120b")
    agent = InvestigatorAgent(llm_client=client)
    rec = agent.investigate(_bundle())

    assert rec.classifier_mode == "llm"
    assert rec.model_version == "openai/gpt-oss-120b"
    assert rec.output.cause == CauseLabel.BANK_DEGRADATION
    assert rec.evidence_valid is True
    assert rec.estimated_cost_usd > 0


def test_groq_http_error_falls_back_to_rules(monkeypatch) -> None:
    def fake_post_error(self, url, headers=None, json=None):
        return httpx.Response(
            503,
            json={"error": {"message": "Service unavailable"}},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post_error)
    client = GroqInvestigatorClient(api_key="gsk_fake_test_key", model="openai/gpt-oss-120b")
    agent = InvestigatorAgent(llm_client=client)
    rec = agent.investigate(_bundle())

    assert rec.classifier_mode == "rules_fallback"
    assert rec.output.cause == CauseLabel.BANK_DEGRADATION
    assert rec.evidence_valid is True


def test_pre_llm_gate_blocks_llm_on_low_sample_or_low_effect() -> None:
    class MustNotBeCalledClient:
        def investigate(self, system_prompt, evidence_payload):
            raise AssertionError("LLM must not be called for sub-threshold windows")

    now = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)
    low_sample_bundle = IncidentEvidenceBundle(
        incident_id="inc_low_n",
        segment={"method": "upi", "vpa_handle": "oksbi"},
        window_start=now,
        window_end=now + timedelta(minutes=10),
        window_attempts=12,
        window_failures=6,
        baseline_attempts=300,
        baseline_failures=24,
        failure_records=[{"error_code": "GATEWAY_ERROR", "error_reason": "bank_downtime"}],
        downtimes=[],
        recent_deploy_changes=[],
        affected_order_refs=[],
    )
    agent = InvestigatorAgent(llm_client=MustNotBeCalledClient())
    rec = agent.investigate(low_sample_bundle)
    assert rec.output.cause == CauseLabel.NO_INCIDENT
    assert rec.classifier_mode == "rules_only"
    assert rec.estimated_cost_usd == 0.0


def test_v3_investigator_suite_balanced_and_operational_metrics() -> None:
    from collections import Counter

    from evaluation.hard_incidents_v3 import build_hard_incident_cases_v3
    from evaluation.run_groq_benchmark import _eval_agent

    cases = build_hard_incident_cases_v3()
    assert len(cases) == 60
    counts = Counter(true_cause for _, true_cause in cases)
    assert all(counts[c.value] == 10 for c in CauseLabel)

    res = _eval_agent("rules_only", InvestigatorAgent(llm_client=None), cases)
    assert res["count"] == 60
    assert res["no_incident_count"] == 10
    assert res["active_incident_count"] == 40
    assert res["unclear_count"] == 10
    for key in (
        "false_incident_declaration_rate",
        "missed_incident_rate",
        "unclear_abstention_recall",
        "unclear_human_review_recall",
        "failure_to_abstain_rate",
        "unnecessary_abstention_rate",
        "per_class_recall",
    ):
        assert key in res
