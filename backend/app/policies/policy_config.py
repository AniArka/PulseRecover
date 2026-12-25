"""Configurable demo policy limits and defaults."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


@dataclass(frozen=True)
class PolicyConfig:
    policy_version: str = "v1.0.0"
    merchant_timezone: str = "Asia/Kolkata"
    quiet_hours_start: int = 21  # 21:00 local time
    quiet_hours_end: int = 9     # 09:00 local time
    max_messages_48h: int = 2
    max_insufficient_funds_reminders: int = 1
    recovery_window_hours: int = 48
    max_hold_hours: float = 6.0
    reconciliation_delay_minutes: int = 5
    followup_delay_hours: int = 12
    high_value_approval_threshold_paise: int = 400_000  # INR 4,000

    def is_quiet_hours(self, at_utc: datetime) -> bool:
        local_dt = at_utc.astimezone(ZoneInfo(self.merchant_timezone))
        hour = local_dt.hour
        if self.quiet_hours_start > self.quiet_hours_end:
            return hour >= self.quiet_hours_start or hour < self.quiet_hours_end
        return self.quiet_hours_start <= hour < self.quiet_hours_end

    def next_permitted_time(self, at_utc: datetime) -> datetime:
        """Return the next UTC timestamp outside quiet hours."""
        tz = ZoneInfo(self.merchant_timezone)
        local_dt = at_utc.astimezone(tz)
        if not self.is_quiet_hours(at_utc):
            return at_utc
        if local_dt.hour >= self.quiet_hours_start:
            next_day = (local_dt + timedelta(days=1)).replace(
                hour=self.quiet_hours_end, minute=0, second=0, microsecond=0
            )
        else:
            next_day = local_dt.replace(
                hour=self.quiet_hours_end, minute=0, second=0, microsecond=0
            )
        return next_day.astimezone(at_utc.tzinfo or ZoneInfo("UTC"))
