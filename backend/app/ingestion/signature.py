"""Webhook signature verification and payload redaction utilities."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

REDACT_KEYS = {"email", "contact", "phone", "vpa", "card", "notes"}


def verify_razorpay_signature(raw_body: bytes, signature: str | None, secret: str) -> bool:
    """Verify Razorpay webhook HMAC-SHA256 signature against raw request bytes."""
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def redact_payload(obj: Any) -> Any:
    """Redact sensitive customer/payment fields before logging or exposing."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if k == "vpa" and isinstance(v, str) and "@" in v:
                # Preserve only the VPA handle (provider/PSP) while redacting user identifier.
                out[k] = f"***@{v.split('@', 1)[1]}"
            elif k in REDACT_KEYS and v is not None:
                out[k] = f"<REDACTED:{type(v).__name__}>"
            else:
                out[k] = redact_payload(v)
        return out
    if isinstance(obj, list):
        return [redact_payload(item) for item in obj]
    return obj
