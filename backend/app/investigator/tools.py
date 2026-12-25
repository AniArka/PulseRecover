"""Bounded read-only investigator tools and evidence store (max 6 calls/incident)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from backend.app.ingestion.signature import redact_payload


class ToolBudgetExceededError(RuntimeError):
    """Raised when an investigator exceeds the max 6 tool-call cap."""


@dataclass
class IncidentEvidenceBundle:
    """Read-only snapshot of an incident's observable context (zero hidden labels)."""

    incident_id: str
    segment: dict[str, Any]
    window_start: datetime
    window_end: datetime
    window_attempts: int
    window_failures: int
    baseline_attempts: int
    baseline_failures: int
    failure_records: list[dict[str, Any]]
    downtimes: list[dict[str, Any]]
    recent_deploy_changes: list[dict[str, Any]]
    affected_order_refs: list[dict[str, Any]]


class ReadOnlyInvestigatorTools:
    """Exposes the 6 read-only tools from Section 6.5 with strict call budget and evidence tracking."""

    MAX_TOOL_CALLS = 6

    def __init__(self, bundle: IncidentEvidenceBundle) -> None:
        self._bundle = bundle
        self.tool_calls_used: int = 0
        self.evidence_store: dict[str, dict[str, Any]] = {}

    def _consume_call(self, tool_name: str) -> None:
        if self.tool_calls_used >= self.MAX_TOOL_CALLS:
            raise ToolBudgetExceededError(
                f"Tool call budget ({self.MAX_TOOL_CALLS}) exceeded on '{tool_name}'"
            )
        self.tool_calls_used += 1

    def _register_evidence(self, ev_id: str, kind: str, data: dict[str, Any]) -> dict[str, Any]:
        record = {"evidence_id": ev_id, "kind": kind, **data}
        self.evidence_store[ev_id] = record
        return record

    def segment_stats(self, segment: dict[str, Any] | None = None, window: str = "current") -> dict[str, Any]:
        self._consume_call("segment_stats")
        b = self._bundle
        obs_rate = b.window_failures / b.window_attempts if b.window_attempts else 0.0
        base_rate = b.baseline_failures / b.baseline_attempts if b.baseline_attempts else 0.0
        ev_id = f"ev_{b.incident_id}_stats"
        return self._register_evidence(
            ev_id,
            "segment_stats",
            {
                "segment": segment or b.segment,
                "window": window,
                "attempts": b.window_attempts,
                "failures": b.window_failures,
                "failure_rate": round(obs_rate, 4),
                "baseline_attempts": b.baseline_attempts,
                "baseline_rate": round(base_rate, 4),
                "effect_pp": round(obs_rate - base_rate, 4),
            },
        )

    def error_breakdown(self, segment: dict[str, Any] | None = None, window: str = "current") -> dict[str, Any]:
        self._consume_call("error_breakdown")
        b = self._bundle
        reason_counts = Counter(
            rec.get("error_reason") or "unknown" for rec in b.failure_records
        )
        source_counts = Counter(
            rec.get("error_source") or "unknown" for rec in b.failure_records
        )
        code_counts = Counter(
            rec.get("error_code") or "unknown" for rec in b.failure_records
        )
        ev_id = f"ev_{b.incident_id}_errors"
        return self._register_evidence(
            ev_id,
            "error_breakdown",
            {
                "segment": segment or b.segment,
                "window": window,
                "total_failures": len(b.failure_records),
                "by_reason": dict(reason_counts),
                "by_source": dict(source_counts),
                "by_code": dict(code_counts),
            },
        )

    def active_downtimes(self, window: str = "current") -> dict[str, Any]:
        self._consume_call("active_downtimes")
        b = self._bundle
        ev_id = f"ev_{b.incident_id}_downtimes"
        return self._register_evidence(
            ev_id,
            "active_downtimes",
            {
                "window": window,
                "count": len(b.downtimes),
                "downtimes": b.downtimes,
            },
        )

    def recent_changes(self, window: str = "current") -> dict[str, Any]:
        self._consume_call("recent_changes")
        b = self._bundle
        ev_id = f"ev_{b.incident_id}_changes"
        return self._register_evidence(
            ev_id,
            "recent_changes",
            {
                "window": window,
                "count": len(b.recent_deploy_changes),
                "changes": b.recent_deploy_changes,
            },
        )

    def sample_failures(self, segment: dict[str, Any] | None = None, n: int = 5) -> dict[str, Any]:
        self._consume_call("sample_failures")
        b = self._bundle
        bounded_n = max(1, min(int(n), 10))
        redacted_samples = []
        for idx, rec in enumerate(b.failure_records[:bounded_n]):
            safe = redact_payload(rec)
            # Mark any free-text description as untrusted data to mitigate prompt injection
            if "error_description" in safe and safe["error_description"]:
                safe["error_description"] = f"[UNTRUSTED_TEXT] {str(safe['error_description'])[:120]}"
            redacted_samples.append({"sample_idx": idx, **safe})
        ev_id = f"ev_{b.incident_id}_samples"
        return self._register_evidence(
            ev_id,
            "sample_failures",
            {
                "segment": segment or b.segment,
                "samples": redacted_samples,
            },
        )

    def affected_orders(self, incident_id: str | None = None) -> dict[str, Any]:
        self._consume_call("affected_orders")
        b = self._bundle
        ev_id = f"ev_{b.incident_id}_orders"
        return self._register_evidence(
            ev_id,
            "affected_orders",
            {
                "incident_id": incident_id or b.incident_id,
                "count": len(b.affected_order_refs),
                "orders": b.affected_order_refs[:20],
            },
        )
