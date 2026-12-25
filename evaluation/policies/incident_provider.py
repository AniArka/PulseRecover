"""Causal incident context provider for Policy D and its ablations."""

from __future__ import annotations

from datetime import datetime

from backend.app.incidents.detector import AttemptSample, DetectedIncident, DetectionSummary, detect_incidents
from backend.app.incidents.detector_config import DetectorConfig
from backend.app.incidents.downtime import NormalizedDowntimeSignal
from simulator.generators.traffic import SimulationDataset
from simulator.ground_truth.models import SimulatedOrder


def build_detector_inputs(
    dataset: SimulationDataset,
) -> tuple[list[AttemptSample], list[NormalizedDowntimeSignal]]:
    attempts = [
        AttemptSample(
            timestamp=a.timestamp,
            method=a.method,
            vpa_handle=a.vpa_handle,
            bank=a.bank,
            failed=(a.status == "FAILED"),
            error_reason=a.error_reason,
            error_source=a.error_source,
        )
        for a in dataset.attempts
    ]
    downtimes = [
        NormalizedDowntimeSignal(
            downtime_id=dt.downtime_id,
            source="simulator",
            method=dt.method,
            vpa_handle=dt.vpa_handle,
            bank=None,
            issuer=None,
            started_at=dt.started_at,
            resolved_at=dt.resolved_at,
            severity=dt.severity,
        )
        for dt in dataset.provider_downtimes
    ]
    return attempts, downtimes


class DetectedIncidentContextProvider:
    """Strictly causal Policy D context lookup from detected incidents."""

    def __init__(
        self,
        summary: DetectionSummary,
        *,
        allow_alternative: bool = True,
        alternative_method: str = "netbanking",
    ) -> None:
        self.incidents = summary.incidents
        self.allow_alternative = allow_alternative
        self.alternative_method = alternative_method

    @classmethod
    def from_dataset(
        cls,
        dataset: SimulationDataset,
        cfg: DetectorConfig | None = None,
        *,
        use_downtimes: bool = True,
        use_anomaly_detector: bool = True,
        allow_alternative: bool = True,
    ) -> tuple[DetectedIncidentContextProvider, DetectionSummary]:
        attempts, downtimes = build_detector_inputs(dataset)
        summary = detect_incidents(
            attempts=attempts,
            downtimes=downtimes,
            start_time=dataset.start_time,
            end_time=dataset.end_time,
            cfg=cfg,
            use_downtimes=use_downtimes,
            use_anomaly_detector=use_anomaly_detector,
        )
        return cls(summary, allow_alternative=allow_alternative), summary

    @staticmethod
    def _matches(inc: DetectedIncident, order: SimulatedOrder) -> bool:
        inc_method = inc.segment.get("method")
        inc_vpa = inc.segment.get("vpa_handle")
        att = order.initial_attempt
        if inc_method != att.method:
            return False
        if inc_vpa is None:
            return True
        return inc_vpa == att.vpa_handle

    def get_incident_context(
        self,
        order: SimulatedOrder,
        at_time: datetime,
    ) -> tuple[bool, bool, bool, str | None, str | None, bool, datetime | None]:
        active_matches: list[DetectedIncident] = []
        resolved_matches: list[DetectedIncident] = []

        for inc in self.incidents:
            # Strict causality: never observe an incident before detected_at
            if inc.detected_at > at_time:
                continue
            if not self._matches(inc, order):
                continue

            is_resolved_now = inc.resolved_at is not None and inc.resolved_at <= at_time
            if not is_resolved_now:
                active_matches.append(inc)
            elif order.created_at <= inc.resolved_at:
                resolved_matches.append(inc)

        # Check if any active incident is actually a merchant integration error or customer-side spike
        for inc in active_matches:
            if inc.dominant_error_source == "merchant":
                return (False, False, False, None, "merchant_integration_error", False, None)

        route_active = [
            inc
            for inc in active_matches
            if inc.dominant_error_reason != "insufficient_funds"
        ]

        if route_active:
            # Check if alternative method is itself free of active incidents at `at_time`
            alt_degraded = any(
                inc.detected_at <= at_time
                and (inc.resolved_at is None or at_time < inc.resolved_at)
                and inc.segment.get("method") == self.alternative_method
                for inc in self.incidents
            )
            healthy_alt = self.allow_alternative and (not alt_degraded)
            return (
                True,
                False,
                healthy_alt,
                self.alternative_method if healthy_alt else None,
                None,
                False,
                None,  # Never leak future resolved_at while incident is still open
            )

        if resolved_matches:
            latest_res = max(inc.resolved_at for inc in resolved_matches if inc.resolved_at is not None)
            return (False, True, False, None, None, False, latest_res)

        return (False, False, False, None, None, False, None)
