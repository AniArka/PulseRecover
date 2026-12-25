"""Read-only investigator schemas, allowed causes, and evidence validation."""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class CauseLabel(str, Enum):
    BANK_DEGRADATION = "bank_degradation"
    UPI_FLOW_DEGRADATION = "upi_flow_degradation"
    MERCHANT_INTEGRATION_ERROR = "merchant_integration_error"
    CUSTOMER_SIDE_SPIKE = "customer_side_spike"
    NO_INCIDENT = "no_incident"
    UNCLEAR = "unclear"


ALLOWED_ADVISORY_HINTS = {
    "hold_same_route_nudges",
    "offer_alternative",
    "alert_merchant_hold",
    "standard_recovery",
    "escalate_human_review",
}


class InvestigationOutput(BaseModel):
    incident_id: str
    cause: CauseLabel
    confidence: float = Field(..., ge=0.0, le=1.0)
    supporting_evidence_ids: list[str] = Field(default_factory=list)
    contradictory_evidence_ids: list[str] = Field(default_factory=list)
    unknowns: list[str] = Field(default_factory=list)
    recommended_hint: Literal[
        "hold_same_route_nudges",
        "offer_alternative",
        "alert_merchant_hold",
        "standard_recovery",
        "escalate_human_review",
    ]
    human_review_required: bool

    @field_validator("supporting_evidence_ids")
    @classmethod
    def require_evidence_for_non_unclear(cls, v: list[str], info) -> list[str]:
        cause = info.data.get("cause")
        if cause not in {None, CauseLabel.UNCLEAR} and len(v) == 0:
            raise ValueError("supporting_evidence_ids must not be empty for concrete diagnoses")
        return v


class InvestigationRecord(BaseModel):
    output: InvestigationOutput
    classifier_mode: Literal["llm", "rules_only", "rules_fallback"]
    model_version: str
    prompt_version: str
    tool_calls_used: int
    latency_ms: float
    estimated_cost_usd: float
    fallback_reason: str | None = None
    evidence_valid: bool = True
    unsupported_claim_detected: bool = False


def validate_evidence_ids(
    output: InvestigationOutput,
    valid_evidence_ids: set[str],
) -> tuple[bool, list[str]]:
    """Verify every cited evidence ID exists in the incident's evidence store."""
    cited = set(output.supporting_evidence_ids) | set(output.contradictory_evidence_ids)
    invalid = sorted(cited - valid_evidence_ids)
    return (len(invalid) == 0), invalid
