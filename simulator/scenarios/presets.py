"""Scenario generators for injected incidents over a multi-day simulation window."""

from __future__ import annotations

from datetime import datetime, timedelta

from simulator.ground_truth.models import InjectedIncident, paired_rng


def build_default_incidents(seed: int, sim_start: datetime, duration_days: int) -> list[InjectedIncident]:
    """Generate a reproducible mix of incident types across the simulation horizon.

    Includes bank degradations (with and without provider downtime), UPI flow
    degradations, misleading error codes, merchant integration error bursts,
    and customer-side insufficient funds spikes.
    """
    rng = paired_rng(seed, "incident_schedule")
    total_hours = duration_days * 24

    def _daytime_offset(day_idx: int, min_ist_hour: int = 10, max_ist_hour: int = 16) -> datetime:
        # IST = UTC + 5h30m, so 10:00-16:00 IST is 04:30-10:30 UTC
        utc_hour = rng.randint(min_ist_hour, max_ist_hour) - 5
        return sim_start + timedelta(days=day_idx, hours=utc_hour, minutes=30)

    incidents = [
        # 1. Bank/VPA degradation WITH provider downtime signal (daytime IST)
        InjectedIncident(
            incident_id=f"inc_sim_{seed}_01",
            segment={"method": "upi", "vpa_handle": "oksbi"},
            true_cause="bank_degradation",
            start_time=(t1 := _daytime_offset(0, 10, 15)),
            end_time=t1 + timedelta(minutes=rng.choice([180, 240])),
            degraded_failure_rate=0.65,
            provider_downtime_emitted=True,
            provider_downtime_delay_minutes=2,
        ),
        # 2. UPI flow degradation WITHOUT provider downtime signal (daytime IST)
        InjectedIncident(
            incident_id=f"inc_sim_{seed}_02",
            segment={"method": "upi", "vpa_handle": "ybl"},
            true_cause="upi_flow_degradation",
            start_time=(t2 := _daytime_offset(1, 11, 15)),
            end_time=t2 + timedelta(minutes=rng.choice([180, 240])),
            degraded_failure_rate=0.60,
            provider_downtime_emitted=False,
        ),
        # 3. Bank degradation with misleading error codes (daytime IST)
        InjectedIncident(
            incident_id=f"inc_sim_{seed}_03",
            segment={"method": "upi", "vpa_handle": "ptaxis"},
            true_cause="bank_degradation",
            start_time=(t3 := _daytime_offset(2, 10, 15)),
            end_time=t3 + timedelta(minutes=rng.choice([150, 180])),
            degraded_failure_rate=0.58,
            provider_downtime_emitted=rng.choice([True, False]),
            provider_downtime_delay_minutes=5,
            misleading_error_code=True,
        ),
        # 4. Merchant integration error burst (across all UPI traffic)
        InjectedIncident(
            incident_id=f"inc_sim_{seed}_04",
            segment={"method": "upi", "vpa_handle": None},
            true_cause="merchant_integration_error",
            start_time=(t4 := _daytime_offset(3, 12, 16)),
            end_time=t4 + timedelta(minutes=60),
            degraded_failure_rate=0.45,
            provider_downtime_emitted=False,
        ),
        # 5. Customer-side insufficient funds spike (NOT a route degradation)
        InjectedIncident(
            incident_id=f"inc_sim_{seed}_05",
            segment={"method": "upi", "vpa_handle": "ibl"},
            true_cause="customer_side_spike",
            start_time=(t5 := _daytime_offset(4, 11, 15)),
            end_time=t5 + timedelta(minutes=90),
            degraded_failure_rate=0.40,
            provider_downtime_emitted=False,
        ),
    ]
    return sorted(incidents, key=lambda inc: inc.start_time)
