"""Plain-English explanations for held, pending_approval, blocked, and sent recovery actions."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from backend.app.db.models import Action, Incident, Job


def _format_ist_time(dt: datetime | None, tz_name: str = "Asia/Kolkata") -> str | None:
    if dt is None:
        return None
    aware = dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    local_dt = aware.astimezone(ZoneInfo(tz_name))
    return local_dt.strftime("%H:%M IST")


def _describe_incident_target(incident: Incident | None) -> str:
    if incident is None:
        return "payment route downtime"
    seg = incident.segment_json or {}
    method = str(seg.get("method") or "payment").upper()
    target = seg.get("vpa_handle") or seg.get("bank")
    if target:
        return f"{method} downtime on {target}"
    return f"{method} downtime"


def explain_action_plain_text(
    action: Action,
    incident: Incident | None,
    pending_job: Job | None,
    merchant_timezone: str = "Asia/Kolkata",
) -> str:
    """Return a single plain-English sentence explaining an action's current status.

    Bases the explanation strictly on ``action.decision_reason`` and ``action.status``
    (never stale audit entries) and formats any scheduled ``pending_job.run_after``
    in the merchant's timezone without promising a retry if no job exists.
    """
    reason = (action.decision_reason or "").lower()
    status = action.status
    next_time = _format_ist_time(pending_job.run_after, merchant_timezone) if pending_job else None

    if status == "sent":
        return "Sent: Payment Link sent (simulated message)."

    if status == "rejected":
        return "Stopped: rejected by merchant operator."

    # Check specific reason rules first
    if "already paid" in reason or "order paid" in reason:
        return "Stopped: order is paid."

    if "opted out" in reason or "consent" in reason:
        return "Stopped: customer has not consented or has opted out."

    if "limit" in reason or "48h" in reason or "expired" in reason:
        return "Stopped: message limit or 48-hour window reached."

    if "kill switch" in reason:
        return "Stopped: global kill switch is enabled."

    if "ambiguous" in reason or "reconciliation" in reason:
        return "Stopped: payment state is ambiguous; reconciling before contact."

    if "fraud" in reason or "risk" in reason:
        return "Stopped: fraud or risk signal detected."

    if "max hold" in reason:
        return "Needs review: held for over 6 hours."

    if "merchant integration error" in reason:
        return "Held: merchant integration error detected; customer nudges paused."

    if "quiet hours" in reason:
        if next_time:
            return f"Waiting: no messages from 21:00 to 09:00. Will retry at {next_time}."
        return "Waiting: no messages from 21:00 to 09:00."

    if status == "pending_approval":
        if "unknowns" in reason or "contradictory" in reason or "unclear" in reason:
            return "Waiting for you: uncertain diagnosis requires review."
        return "Waiting for you: high-value order."

    if status == "held" or ("active incident" in reason and "no active incident" not in reason) or "hold nudge" in reason:
        desc = _describe_incident_target(incident)
        if next_time:
            return f"Held: {desc}. Next check at {next_time}."
        return f"Held: {desc}."

    return action.decision_reason or f"Status: {status}"
