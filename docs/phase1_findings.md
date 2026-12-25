# Phase 1 — Razorpay Test Mode Spike Findings

**Date:** 2026-12-26  
**Environment:** Razorpay Test Mode (`rzp_test_...`)  
**Status:** Exit criteria met (Standard Payment Link created, completed, and reconciled; Downtime API verified; offline webhook signature & redaction verified).

---

## 1. Standard Payment Link Lifecycle (`POST /v1/payment_links` & `GET /v1/payment_links/{id}`)

- **Creation (`POST /v1/payment_links`):**
  - `upi_link` is `false` (Standard Payment Link).
  - Returns `id` (e.g., `plink_UGQJIkB7SQFBmg`), `short_url` (`https://rzp.io/rzp/7NYsMKQT`), `status: "created"`, `reference_id`, and `payments: null`.
  - **Important observation:** `order_id` is **not** present on initial Payment Link creation; Razorpay creates and attaches `order_id` (`order_UGQKMSIraTl31k`) when the customer opens/attempts the hosted checkout.
  - **Validation constraint observed:** Customer `contact` rejects recurring digits (e.g., `+919999999999` returned `HTTP 400 BAD_REQUEST_ERROR: Recurring digits in customer contact are disallowed`).

- **Completion & Reconciliation (`GET /v1/payment_links/{id}`, `GET /v1/orders/{order_id}/payments`, `GET /v1/payments/{payment_id}`):**
  - Completed via hosted Test Mode checkout (`method: "netbanking"`, `bank: "CNRB"`).
  - Payment Link transitioned: `created` → `paid` (`amount_paid: 10000`, `payments[0].status: "captured"`).
  - Payment entity (`pay_UGQR1QRDKWr1GI`) fields observed:
    - Core: `id`, `entity: "payment"`, `amount`, `currency`, `status: "captured"`, `captured: true`, `order_id`
    - Instrument/segment fields: `method`, `bank` (`"CNRB"`), `vpa` (`null` for netbanking), `wallet` (`null`), `card_id` (`null`), `acquirer_data` (`{"bank_transaction_id": "5127591"}`)
    - Error fields (all `null` on success): `error_code`, `error_description`, `error_source`, `error_step`, `error_reason`
  - **Design implication:** Because `order_id` is not known until payment attempt/webhook, PulseRecover must link the internal `orders.id` via `reference_id` (passed at link creation) and update `orders.provider_order_id` when `order_id` appears.

---

## 2. Payment Downtime API (`GET /v1/payments/downtimes`)

- **Access:** `HTTP 200` in Test Mode (`37` active `payment.downtime` items returned).
- **Observed schema per item:**
  - `id` (`down_...`), `entity: "payment.downtime"`
  - `method`: `"upi"`, `"netbanking"`, `"card"`, `"fpx"`
  - `begin` (epoch seconds), `end` (`null` while ongoing), `status: "started"`, `scheduled` (`bool`), `severity` (`"high"`)
  - `instrument`:
    - For `upi`: `{"vpa_handle": "ibl" | "ybl" | "ptaxis" | "oksbi" | "upi" | "naviaxis"}`
    - For `netbanking` / `fpx`: `{"bank": "DLXB" | "BARB_R" | "UBIN" | ...}`
    - For `card`: `{"issuer": "BKID" | "PUNB" | ...}`
  - `action`: `{"code": "display_warning_message", "display_message": "..."}`
- **Design implication:** Live downtime signals are available in Test Mode, and normalize cleanly into the internal incident-signal model alongside synthetic downtime events. Note that Razorpay UPI downtimes key on `instrument.vpa_handle` (e.g., `ybl`, `oksbi`, `ptaxis`), whereas failed payments may or may not expose `vpa`—confirming Section 4.4's rule to build segments only from actually available fields.

---

## 3. Webhook Signature & Redaction Verification

- Verified in [tests/test_phase1_signature.py](file:///d:/Razorpay/tests/test_phase1_signature.py) (`3 passed`):
  - Raw-body HMAC-SHA256 verification against `X-Razorpay-Signature` using `RAZORPAY_WEBHOOK_SECRET`.
  - Extraction of `X-Razorpay-Event-Id` for idempotent deduplication.
  - Redaction of `email`, `contact`, `phone`, `vpa`, `card`, and `notes` before persistence/logging.
- Live webhook delivery via tunnel (`ngrok` / `cloudflared` → `POST /webhooks/razorpay`) can be tested at any time using [scripts/webhook_inspector.py](file:///d:/Razorpay/scripts/webhook_inspector.py).
