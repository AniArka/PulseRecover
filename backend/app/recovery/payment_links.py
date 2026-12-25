"""Standard Payment Link adapters (Razorpay Test Mode and isolated Simulator)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

import httpx


@dataclass(frozen=True)
class PaymentLinkResult:
    link_id: str
    short_url: str
    reference_id: str
    status: str
    provider: str


class PaymentLinkAdapter(Protocol):
    def create_standard_link(
        self,
        *,
        amount_paise: int,
        currency: str,
        reference_id: str,
        description: str,
    ) -> PaymentLinkResult: ...

    def find_by_reference(self, reference_id: str) -> PaymentLinkResult | None: ...


class SimulatedPaymentLinkAdapter:
    """In-memory / deterministic Test simulator adapter for offline demos & tests."""

    def __init__(self) -> None:
        self._by_ref: dict[str, PaymentLinkResult] = {}

    def create_standard_link(
        self,
        *,
        amount_paise: int,
        currency: str,
        reference_id: str,
        description: str,
    ) -> PaymentLinkResult:
        if reference_id in self._by_ref:
            return self._by_ref[reference_id]
        link_id = f"plink_sim_{uuid.uuid4().hex[:12]}"
        res = PaymentLinkResult(
            link_id=link_id,
            short_url=f"https://rzp.io/rzp/sim_{link_id[-8:]}",
            reference_id=reference_id,
            status="created",
            provider="simulator",
        )
        self._by_ref[reference_id] = res
        return res

    def find_by_reference(self, reference_id: str) -> PaymentLinkResult | None:
        return self._by_ref.get(reference_id)


class RazorpayPaymentLinkAdapter:
    """Live Razorpay Test Mode Standard Payment Link adapter."""

    BASE_URL = "https://api.razorpay.com/v1"

    def __init__(self, key_id: str, key_secret: str, timeout_seconds: float = 10.0) -> None:
        if not key_id.startswith("rzp_test_"):
            raise ValueError("Refusing non-test Razorpay key in demo adapter")
        self.auth = (key_id, key_secret)
        self.timeout = timeout_seconds

    def create_standard_link(
        self,
        *,
        amount_paise: int,
        currency: str,
        reference_id: str,
        description: str,
    ) -> PaymentLinkResult:
        payload = {
            "amount": amount_paise,
            "currency": currency,
            "accept_partial": False,
            "reference_id": reference_id,
            "description": description,
            "notify": {"sms": False, "email": False},
            "reminder_enable": False,
            "notes": {"source": "pulserecover_recovery"},
        }
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.post(f"{self.BASE_URL}/payment_links", auth=self.auth, json=payload)
            resp.raise_for_status()
            data = resp.json()
        return PaymentLinkResult(
            link_id=str(data["id"]),
            short_url=str(data["short_url"]),
            reference_id=reference_id,
            status=str(data.get("status", "created")),
            provider="razorpay_test",
        )

    def find_by_reference(self, reference_id: str) -> PaymentLinkResult | None:
        # Query Razorpay payment_links filtered by reference_id before retrying after timeout
        with httpx.Client(timeout=self.timeout) as client:
            resp = client.get(
                f"{self.BASE_URL}/payment_links",
                auth=self.auth,
                params={"reference_id": reference_id},
            )
            if not resp.is_success:
                return None
            items = resp.json().get("items") or []
            if not items:
                return None
            first = items[0]
            return PaymentLinkResult(
                link_id=str(first["id"]),
                short_url=str(first["short_url"]),
                reference_id=reference_id,
                status=str(first.get("status", "created")),
                provider="razorpay_test",
            )
