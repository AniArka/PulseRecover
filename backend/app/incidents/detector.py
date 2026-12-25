"""Incident detector combining provider downtime signals and merchant-level statistical anomalies."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from backend.app.incidents.detector_config import DetectorConfig
from backend.app.incidents.downtime import NormalizedDowntimeSignal
from backend.app.incidents.stats import benjamini_hochberg, one_sided_binomial_p_value


@dataclass(frozen=True)
class AttemptSample:
    timestamp: datetime
    method: str
    vpa_handle: str | None
    bank: str | None
    failed: bool
    error_reason: str | None = None
    error_source: str | None = None


@dataclass
class DetectedIncident:
    incident_id: str
    segment: dict[str, Any]
    detected_at: datetime
    resolved_at: datetime | None
    detector_version: str
    signal_types: list[str]
    evidence: dict[str, Any]
    dominant_error_reason: str | None = None
    dominant_error_source: str | None = None

    @property
    def status(self) -> str:
        return "resolved" if self.resolved_at is not None else "open"


@dataclass
class DetectionSummary:
    incidents: list[DetectedIncident]
    insufficient_data_checks: int
    total_segment_checks: int


def _segment_key(sample: AttemptSample) -> tuple[str, str | None, str | None]:
    # Never invent missing bank/VPA identifiers; fall back to broader segment.
    return (sample.method, sample.vpa_handle, sample.bank)


def _segment_dict(key: tuple[str, str | None, str | None]) -> dict[str, Any]:
    method, vpa_handle, bank = key
    seg: dict[str, Any] = {"method": method}
    if vpa_handle is not None:
        seg["vpa_handle"] = vpa_handle
    if bank is not None:
        seg["bank"] = bank
    return seg


def detect_incidents(
    attempts: list[AttemptSample],
    downtimes: list[NormalizedDowntimeSignal],
    start_time: datetime,
    end_time: datetime,
    cfg: DetectorConfig | None = None,
    use_downtimes: bool = True,
    use_anomaly_detector: bool = True,
) -> DetectionSummary:
    """Run causal sliding-window incident detection across [start_time, end_time].

    Evaluates every ``cfg.step_minutes`` tick using only attempts with
    ``timestamp <= tick`` (no future leakage).
    """
    cfg = cfg or DetectorConfig()
    if not attempts and not (use_downtimes and downtimes):
        return DetectionSummary(incidents=[], insufficient_data_checks=0, total_segment_checks=0)

    ordered_attempts = sorted(attempts, key=lambda a: a.timestamp)
    active_downtimes = downtimes if use_downtimes else []

    # Discover segments present in observed data or downtimes
    known_segments: set[tuple[str, str | None, str | None]] = set()
    for a in ordered_attempts:
        known_segments.add(_segment_key(a))
    for dt in active_downtimes:
        known_segments.add(dt.segment_key)
    segment_list = sorted(known_segments, key=lambda k: (k[0], k[1] or "", k[2] or ""))

    window_delta = timedelta(minutes=cfg.rolling_window_minutes)
    baseline_delta = timedelta(hours=cfg.baseline_lookback_hours)
    step_delta = timedelta(minutes=cfg.step_minutes)

    # Per-segment sliding queues for fast O(N) replay
    win_q: dict[tuple[str, str | None, str | None], deque[AttemptSample]] = {
        s: deque() for s in segment_list
    }
    win_fail_count: dict[tuple[str, str | None, str | None], int] = {s: 0 for s in segment_list}

    base_q: dict[tuple[str, str | None, str | None], deque[AttemptSample]] = {
        s: deque() for s in segment_list
    }
    base_fail_count: dict[tuple[str, str | None, str | None], int] = {s: 0 for s in segment_list}

    open_incidents: dict[tuple[str, str | None, str | None], DetectedIncident] = {}
    anomaly_streak: dict[tuple[str, str | None, str | None], int] = {s: 0 for s in segment_list}
    normal_streak: dict[tuple[str, str | None, str | None], int] = {s: 0 for s in segment_list}
    all_incidents: list[DetectedIncident] = []
    inc_seq = 0

    insufficient_data_checks = 0
    total_segment_checks = 0

    att_idx = 0
    n_att = len(ordered_attempts)

    tick = start_time + step_delta
    while tick <= end_time:
        # 1. Advance new attempts up to `tick` into window queue
        while att_idx < n_att and ordered_attempts[att_idx].timestamp <= tick:
            sample = ordered_attempts[att_idx]
            att_idx += 1
            seg = _segment_key(sample)
            win_q[seg].append(sample)
            if sample.failed:
                win_fail_count[seg] += 1

        win_cutoff = tick - window_delta
        base_cutoff = tick - window_delta - baseline_delta

        # 2. Move expired window samples into baseline (unless that segment is currently in an open incident,
        #    preventing active outages from poisoning the baseline rate).
        for seg in segment_list:
            q = win_q[seg]
            while q and q[0].timestamp <= win_cutoff:
                old = q.popleft()
                if old.failed:
                    win_fail_count[seg] -= 1
                if seg not in open_incidents:
                    base_q[seg].append(old)
                    if old.failed:
                        base_fail_count[seg] += 1

            bq = base_q[seg]
            while bq and bq[0].timestamp < base_cutoff:
                very_old = bq.popleft()
                if very_old.failed:
                    base_fail_count[seg] -= 1

        # 3. Evaluate Signal B (merchant statistical anomaly) across all segments with BH FDR correction
        tested_segs: list[tuple[str, str | None, str | None]] = []
        p_values: list[float] = []
        stats_by_seg: dict[tuple[str, str | None, str | None], dict[str, Any]] = {}

        for seg in segment_list:
            total_segment_checks += 1
            n_win = len(win_q[seg])
            n_base = len(base_q[seg])

            if not use_anomaly_detector or n_win < cfg.min_window_observations or n_base < cfg.min_baseline_observations:
                insufficient_data_checks += 1
                stats_by_seg[seg] = {
                    "status": "INSUFFICIENT_DATA",
                    "n_win": n_win,
                    "n_base": n_base,
                }
                continue

            k_win = win_fail_count[seg]
            k_base = base_fail_count[seg]
            p_base = max(1e-6, k_base / n_base)
            p_obs = k_win / n_win
            effect_pp = p_obs - p_base
            p_val = one_sided_binomial_p_value(k_win, n_win, p_base)

            tested_segs.append(seg)
            p_values.append(p_val)
            stats_by_seg[seg] = {
                "status": "TESTED",
                "n_win": n_win,
                "k_win": k_win,
                "p_obs": p_obs,
                "n_base": n_base,
                "k_base": k_base,
                "p_base": p_base,
                "effect_pp": effect_pp,
                "p_value": p_val,
            }

        bh_rejected = benjamini_hochberg(p_values, cfg.fdr_alpha) if p_values else []
        anomaly_segs: set[tuple[str, str | None, str | None]] = set()
        for seg, rejected in zip(tested_segs, bh_rejected):
            st = stats_by_seg[seg]
            if (
                rejected
                and st["p_value"] < cfg.p_value_threshold
                and st["effect_pp"] >= cfg.min_effect_pp
            ):
                anomaly_segs.add(seg)

        # 4. Evaluate Signal A (provider downtime) and fuse with Signal B + hysteresis
        for seg in segment_list:
            matching_dts = [
                dt
                for dt in active_downtimes
                if dt.method == seg[0]
                and (dt.vpa_handle is None or dt.vpa_handle == seg[1])
                and (dt.bank is None or dt.bank == seg[2])
                and dt.started_at <= tick
                and (dt.resolved_at is None or tick <= dt.resolved_at)
            ]
            has_downtime = len(matching_dts) > 0
            has_anomaly = seg in anomaly_segs
            st = stats_by_seg[seg]

            if has_anomaly:
                anomaly_streak[seg] += 1
            else:
                anomaly_streak[seg] = 0

            anomaly_confirmed = has_anomaly and (
                anomaly_streak[seg] >= cfg.consecutive_anomaly_ticks_to_open
            )

            if has_downtime or anomaly_confirmed:
                normal_streak[seg] = 0
                if seg not in open_incidents:
                    inc_seq += 1
                    signals = []
                    if has_downtime:
                        signals.append("provider_downtime")
                    if anomaly_confirmed:
                        signals.append("merchant_anomaly")

                    # Summarize dominant observable error reason/source in window
                    reason_counts: dict[str, int] = {}
                    source_counts: dict[str, int] = {}
                    for s in win_q[seg]:
                        if s.failed:
                            if s.error_reason:
                                reason_counts[s.error_reason] = reason_counts.get(s.error_reason, 0) + 1
                            if s.error_source:
                                source_counts[s.error_source] = source_counts.get(s.error_source, 0) + 1
                    dom_reason = max(reason_counts, key=reason_counts.get) if reason_counts else None
                    dom_source = max(source_counts, key=source_counts.get) if source_counts else None

                    inc = DetectedIncident(
                        incident_id=f"inc_det_{inc_seq:05d}",
                        segment=_segment_dict(seg),
                        detected_at=tick,
                        resolved_at=None,
                        detector_version=cfg.detector_version,
                        signal_types=signals,
                        dominant_error_reason=dom_reason,
                        dominant_error_source=dom_source,
                        evidence={
                            "note": "Consistent with a segment degradation; correlation does not prove cause.",
                            "signal_types": signals,
                            "provider_downtime_ids": [d.downtime_id for d in matching_dts],
                            "stats": st,
                            "field_provenance": {
                                "has_vpa_handle": seg[1] is not None,
                                "has_bank": seg[2] is not None,
                            },
                        },
                    )
                    open_incidents[seg] = inc
                    all_incidents.append(inc)
                else:
                    inc = open_incidents[seg]
                    if has_downtime and "provider_downtime" not in inc.signal_types:
                        inc.signal_types.append("provider_downtime")
                    if has_anomaly and "merchant_anomaly" not in inc.signal_types:
                        inc.signal_types.append("merchant_anomaly")
            else:
                if seg in open_incidents:
                    # Pure provider-downtime incidents resolve at the provider's resolved_at timestamp
                    if (
                        "merchant_anomaly" not in open_incidents[seg].signal_types
                        and "provider_downtime" in open_incidents[seg].signal_types
                    ):
                        ended_dts = [
                            dt.resolved_at
                            for dt in active_downtimes
                            if dt.method == seg[0]
                            and (dt.vpa_handle is None or dt.vpa_handle == seg[1])
                            and (dt.bank is None or dt.bank == seg[2])
                            and dt.resolved_at is not None
                        ]
                        open_incidents[seg].resolved_at = max(ended_dts) if ended_dts else tick
                        del open_incidents[seg]
                        normal_streak[seg] = 0
                        continue

                    # Require sufficient normal observations for statistical anomalies (3-window hysteresis)
                    is_sufficient = st.get("status") == "TESTED"
                    still_elevated = is_sufficient and (
                        st["effect_pp"] >= (cfg.min_effect_pp * 0.5) and st["p_value"] < 0.01
                    )
                    if is_sufficient and not still_elevated:
                        normal_streak[seg] += 1
                    else:
                        normal_streak[seg] = 0

                    if normal_streak[seg] >= cfg.resolve_normal_windows:
                        open_incidents[seg].resolved_at = tick
                        del open_incidents[seg]
                        normal_streak[seg] = 0

        tick += step_delta

    return DetectionSummary(
        incidents=all_incidents,
        insufficient_data_checks=insufficient_data_checks,
        total_segment_checks=total_segment_checks,
    )
