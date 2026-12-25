"""Incident detector evaluation metrics: precision, recall, FPR, and detection delay."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from backend.app.incidents.detector import DetectedIncident
from simulator.generators.traffic import SimulationDataset


@dataclass(frozen=True)
class DetectorEvalMetrics:
    injected_count: int
    detectable_injected_count: int
    detected_count: int
    true_positives: int
    false_positives: int
    precision: float
    recall_all: float
    recall_detectable: float
    mean_detection_delay_minutes: float | None


def _overlaps(det: DetectedIncident, inj_start, inj_end, det_end) -> bool:
    det_effective_end = det.resolved_at or det_end
    return det.detected_at <= inj_end + timedelta(minutes=30) and det_effective_end >= inj_start


def _same_segment(det: DetectedIncident, inj_seg: dict) -> bool:
    if det.segment.get("method") != inj_seg.get("method"):
        return False
    inj_vpa = inj_seg.get("vpa_handle")
    det_vpa = det.segment.get("vpa_handle")
    inj_bank = inj_seg.get("bank")
    det_bank = det.segment.get("bank")

    # Broadcast injected incident (no vpa_handle and no bank) matches any segment under that method.
    if inj_vpa is None and inj_bank is None:
        return True
    if inj_vpa is not None and det_vpa != inj_vpa:
        return False
    if inj_bank is not None and det_bank != inj_bank:
        return False
    # Do not match a handle-specific or bank-specific detection against an unrelated sub-dimension.
    if inj_vpa is None and det_vpa is not None:
        return False
    if inj_bank is None and det_bank is not None:
        return False
    return True


def evaluate_detector_against_ground_truth(
    dataset: SimulationDataset,
    detected: list[DetectedIncident],
) -> DetectorEvalMetrics:
    matched_injected: set[str] = set()
    delays: list[float] = []
    tp = 0
    fp = 0

    for det in detected:
        match = None
        for inj in dataset.incidents:
            # Strict one-to-one matching: an already-matched injected incident cannot inflate TP.
            if inj.incident_id in matched_injected:
                continue
            if _same_segment(det, inj.segment) and _overlaps(det, inj.start_time, inj.end_time, dataset.end_time):
                match = inj
                break
        if match is not None:
            matched_injected.add(match.incident_id)
            delay = max(0.0, (det.detected_at - match.start_time).total_seconds() / 60.0)
            delays.append(delay)
            tp += 1
        else:
            fp += 1

    # Determine which injected incidents had >= 20 attempts in at least one 10-min window or emitted downtime
    detectable_ids: set[str] = set()
    for inj in dataset.incidents:
        if inj.provider_downtime_emitted:
            detectable_ids.add(inj.incident_id)
            continue
        seg_attempts = [
            a
            for a in dataset.attempts
            if a.method == inj.segment.get("method")
            and (inj.segment.get("vpa_handle") is None or a.vpa_handle == inj.segment.get("vpa_handle"))
            and (inj.segment.get("bank") is None or a.bank == inj.segment.get("bank"))
            and inj.start_time <= a.timestamp <= inj.end_time
        ]
        # Rough check: >= 20 attempts in any 10-minute slice of the incident
        t = inj.start_time
        while t <= inj.end_time:
            cnt = sum(1 for a in seg_attempts if t <= a.timestamp <= t + timedelta(minutes=10))
            if cnt >= 20:
                detectable_ids.add(inj.incident_id)
                break
            t += timedelta(minutes=5)

    n_det = len(detected)
    n_inj = len(dataset.incidents)
    n_det_inj = len(detectable_ids)

    return DetectorEvalMetrics(
        injected_count=n_inj,
        detectable_injected_count=n_det_inj,
        detected_count=n_det,
        true_positives=tp,
        false_positives=fp,
        precision=tp / n_det if n_det else 1.0,
        recall_all=len(matched_injected) / n_inj if n_inj else 1.0,
        recall_detectable=len(matched_injected & detectable_ids) / n_det_inj if n_det_inj else 1.0,
        mean_detection_delay_minutes=(sum(delays) / len(delays)) if delays else None,
    )
