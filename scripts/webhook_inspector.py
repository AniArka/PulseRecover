"""Phase 1 Webhook Inspector.

Receives Razorpay webhooks, verifies X-Razorpay-Signature against raw bytes,
extracts X-Razorpay-Event-Id, redacts sensitive fields, and logs events to
logs/phase1_webhooks.jsonl for payload/field inspection.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Request

load_dotenv()

LOG_PATH = Path("logs/phase1_webhooks.jsonl")
REDACT_KEYS = {"email", "contact", "phone", "vpa", "card", "notes"}

app = FastAPI(title="PulseRecover Phase 1 Webhook Inspector")


def verify_razorpay_signature(raw_body: bytes, signature: str, secret: str) -> bool:
    """Verify Razorpay webhook HMAC-SHA256 signature against raw request bytes."""
    if not signature or not secret:
        return False
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def redact_payload(obj: Any) -> Any:
    """Redact sensitive customer/payment fields before persisting inspection logs."""
    if isinstance(obj, dict):
        return {
            k: (f"<REDACTED:{type(v).__name__}>" if k in REDACT_KEYS and v is not None else redact_payload(v))
            for k, v in obj.items()
        }
    if isinstance(obj, list):
        return [redact_payload(item) for item in obj]
    return obj


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhooks/razorpay")
async def receive_webhook(
    request: Request,
    x_razorpay_signature: str | None = Header(default=None),
    x_razorpay_event_id: str | None = Header(default=None),
) -> dict[str, Any]:
    raw_body = await request.body()
    secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "").strip()

    if not secret or "xxxx" in secret:
        raise HTTPException(status_code=500, detail="RAZORPAY_WEBHOOK_SECRET not configured")

    if not x_razorpay_signature or not verify_razorpay_signature(raw_body, x_razorpay_signature, secret):
        raise HTTPException(status_code=400, detail="Invalid Razorpay webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=400, detail="Invalid JSON payload") from exc

    record = {
        "received_at": datetime.now(timezone.utc).isoformat(),
        "provider_event_id": x_razorpay_event_id,
        "event": payload.get("event"),
        "contains": payload.get("contains"),
        "payload_redacted": redact_payload(payload.get("payload")),
    }

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    return {"accepted": True, "event": payload.get("event"), "provider_event_id": x_razorpay_event_id}
