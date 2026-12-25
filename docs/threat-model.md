# PulseRecover — Threat Model & Controls

| Threat | Mitigation Implemented |
|---|---|
| Spoofed Razorpay webhooks | Constant-time HMAC-SHA256 verification against raw request bytes (`verify_razorpay_signature`) before JSON parsing. |
| Duplicate or out-of-order webhooks | DB unique constraints on `provider_event_id` and SHA-256 `fingerprint`; monotonic `STATUS_RANK` state machine blocks stale `FAILED` regression over `CAPTURED`. |
| PII & credential leakage | Redacts `email`, `contact`, `phone`, `card`, `notes`, and masks `vpa` to `***@handle` before event storage and investigator tool output; never stores card numbers, CVV, or UPI PIN. |
| Prompt injection in payment error text | Read-only investigator marks descriptions as `[UNTRUSTED_TEXT]`, caps tool calls at 6, validates JSON & evidence IDs against DB store, and falls back to rules-only. |
| LLM unauthorized money movement | PulseRecover never initiates charges; recovery uses Standard Payment Links only, gated by the deterministic strictly-ordered priority policy table (rules 1–19), human approval for high-value orders, and a global kill switch. |
| Simulator abuse in production | `/dev/simulator/*` routes check `APP_ENV` and return `403` outside development/test, plus require a separate `X-Simulator-Key`. |
| Duplicate link creation on crash/timeout | Unique `actions.idempotency_key` (`{order_id}:step_{step}`) and `find_by_reference` reconciliation on timeout or retry. |
