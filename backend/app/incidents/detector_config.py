"""Versioned incident detector configuration."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DetectorConfig:
    detector_version: str = "det_v1.0.0"
    rolling_window_minutes: int = 10
    step_minutes: int = 5
    min_window_observations: int = 20
    min_baseline_observations: int = 100
    baseline_lookback_hours: int = 24
    p_value_threshold: float = 0.001
    min_effect_pp: float = 0.15  # 15 percentage points above baseline
    resolve_normal_windows: int = 3
    fdr_alpha: float = 0.005  # Benjamini-Hochberg FDR control level
