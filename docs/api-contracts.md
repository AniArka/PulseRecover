# PulseRecover — API Contracts

## Authentication
- **Webhooks (`POST /webhooks/razorpay`):** Verified via `X-Razorpay-Signature` (HMAC-SHA256 of raw request body using `RAZORPAY_WEBHOOK_SECRET`).
- **Simulator (`/dev/simulator/*`):** Rejected with `403` when `APP_ENV` is not development/test; requires `X-Simulator-Key`.
- **Dashboard & Operator API (`/api/*`):** Requires `X-Admin-Key`.

## Endpoints
| Method & Path | Purpose |
|---|---|
| `GET /health/live` | Liveness check |
| `GET /health/ready` | Database readiness check (`SELECT 1`) |
| `POST /webhooks/razorpay` | Verify signature, deduplicate, persist event + job atomically |
| `POST /dev/simulator/events` | Inject synthetic payment event (`source="simulator"`) |
| `POST /dev/simulator/downtime` | Inject/resolve synthetic downtime signal |
| `POST /dev/simulator/seed-demo` | Seed an end-to-end demo incident + pending approval + link |
| `POST /api/incidents/detect` | Run statistical detector over persisted payments |
| `GET /api/incidents` | List incidents with segment provenance & evidence |
| `GET /api/incidents/{id}` | Incident detail, affected orders, investigation, actions |
| `POST /api/incidents/{id}/investigate` | Run bounded read-only investigator |
| `GET /api/orders/{id}/timeline` | Order, payment attempts, recovery actions, and audit log |
| `GET /api/recovery-actions` | List recovery actions |
| `POST /api/recovery-actions/{id}/approve` | Approve `pending_approval` action and execute |
| `POST /api/recovery-actions/{id}/reject` | Reject `pending_approval` action |
| `POST /api/recovery/kill-switch` | Toggle global recovery kill switch (`{"enabled": bool}`) |
| `GET /api/audit-log` | List chronological explainable audit entries |
| `GET /api/metrics` | Live attribution metrics + frozen Phase 5 benchmark reports |
