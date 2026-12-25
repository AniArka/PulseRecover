import hashlib
import hmac
import json

from fastapi.testclient import TestClient

from scripts.webhook_inspector import app, verify_razorpay_signature


def _sign(body: bytes, secret: str) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_signature_verification_valid_and_invalid() -> None:
    secret = "test_webhook_secret_123"
    body = b'{"event":"payment.failed","payload":{}}'
    sig = _sign(body, secret)

    assert verify_razorpay_signature(body, sig, secret) is True
    assert verify_razorpay_signature(body, "bad_sig", secret) is False
    assert verify_razorpay_signature(body + b" ", sig, secret) is False


def test_webhook_endpoint_rejects_bad_signature(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", "test_webhook_secret_123")
    monkeypatch.setattr("scripts.webhook_inspector.LOG_PATH", tmp_path / "webhooks.jsonl")

    client = TestClient(app)
    resp = client.post(
        "/webhooks/razorpay",
        content=b'{"event":"payment.captured"}',
        headers={"X-Razorpay-Signature": "invalid"},
    )
    assert resp.status_code == 400


def test_webhook_endpoint_accepts_and_redacts(monkeypatch, tmp_path) -> None:
    secret = "test_webhook_secret_123"
    log_file = tmp_path / "webhooks.jsonl"
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", secret)
    monkeypatch.setattr("scripts.webhook_inspector.LOG_PATH", log_file)

    body = json.dumps(
        {
            "event": "payment.failed",
            "contains": ["payment"],
            "payload": {
                "payment": {
                    "entity": {
                        "id": "pay_test_123",
                        "method": "upi",
                        "vpa": "user@okicici",
                        "email": "user@example.com",
                        "error_code": "BAD_REQUEST_ERROR",
                    }
                }
            },
        }
    ).encode("utf-8")

    client = TestClient(app)
    resp = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": _sign(body, secret),
            "X-Razorpay-Event-Id": "evt_test_001",
        },
    )
    assert resp.status_code == 200
    assert resp.json()["accepted"] is True

    logged = json.loads(log_file.read_text(encoding="utf-8").strip())
    entity = logged["payload_redacted"]["payment"]["entity"]
    assert entity["vpa"] == "<REDACTED:str>"
    assert entity["email"] == "<REDACTED:str>"
    assert entity["method"] == "upi"
