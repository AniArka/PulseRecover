"""Simulated customer notification sender for demo and evaluation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone


@dataclass(frozen=True)
class SimulatedNotification:
    notification_id: str
    order_id: str
    channel: str
    message: str
    link_url: str
    sent_at: datetime


class SimulatedNotificationSender:
    """Never sends real production messages; records simulated sends for auditability."""

    def __init__(self) -> None:
        self.sent: list[SimulatedNotification] = []

    def send(
        self,
        *,
        order_id: str,
        channel: str,
        message: str,
        link_url: str,
    ) -> SimulatedNotification:
        note = SimulatedNotification(
            notification_id=f"msg_sim_{uuid.uuid4().hex[:12]}",
            order_id=order_id,
            channel=channel,
            message=message,
            link_url=link_url,
            sent_at=datetime.now(timezone.utc),
        )
        self.sent.append(note)
        return note
