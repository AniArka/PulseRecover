# PulseRecover

**Incident-aware recovery for failed UPI one-time payments**  
*Razorpay AI Buildathon — Track 03: AI Revenue Recovery*

> **Demo & Verification Disclosure:** Uses Razorpay Test Mode for Standard Payment Link and Downtime API verification, synthetic traffic/incident simulation for reproducible policy comparisons, and simulated customer notification delivery. No live customer money moves and no production messages are sent. Live Razorpay webhook delivery through a public HTTPS tunnel is awaiting webhook secret/tunnel registration; signed webhook ingestion, background worker execution, hold/quiet-hours re-queuing, step-2 follow-ups, incident auto-resolution, and link-to-order reconciliation are verified via automated tests (`37 passed`).

## What We Measured (Including What Broke)

1. **Holding vs. Alternative-Method Offers (30 Unseen Seeds, `HELD_OUT_SEEDS = 101..130`):**
   - **Policy D (immediate alternative offer on active incident) vs. Policy C (cause-aware baseline):** **`+₹15.06`** per eligible failed order (95% CI `[+₹12.01, +₹18.12]`), cutting wasted nudges from `903.0` (C) to `28.5` (D) (`874.4` avoided/run, 95% CI `[847.1, 901.7]`), with `0` unsafe actions.
   - **What we discovered (`D_no_alt`):** Policy D **without** the immediate alternative offer (holding until the incident resolves, then resuming Standard Payment Link recovery) gains **`+₹40.98`** per eligible order over C (95% CI `[+₹37.89, +₹44.07]`). On 3–4 hour outages with a 6-hour willingness half-life, spending the first contact budget on a 50%-acceptance alternative underperforms holding for full-rail recovery.
   - **Live default aligned:** Both the recovery executor and `/dev/simulator/seed-demo` **hold by default during active incidents** and automatically re-queue 30-minute rechecks so held orders resume once the incident resolves.
   - **Failure regimes where D loses to C:** `alternative_acceptance = 0.10` → **`-₹23.93`** per eligible order; mild degradation (`degraded_route_success = 0.60`) → **`-₹22.27`**.

2. **Live Groq (`openai/gpt-oss-120b`) vs. Rules-Only Investigator (Author-Written Hard Cases):**
   - **Run 1 (`hard_incidents_18`, pre-LLM gate disabled):** Overall **`10 / 18` (`55.6%`) tie** between `rules_only` (`0.04 ms`, `$0.00`) and `groq:openai/gpt-oss-120b` (`4,212 ms`, `$0.0084`, `5.6%` fallback). Groq scored `0 / 6` on `no_incident` false alarms and `unclear` abstentions (`rules_only` scored `5 / 6`), showing the LLM ignored low-sample and low-effect statistical guards.
   - **Run 2 (`hard_incidents_v2_18`, 18 new cases with pre-LLM statistical gate enabled):** After enforcing the deterministic sample-size (`< 20`) and effect-size (`< 15pp`) gate before calling Groq, `rules_only` scored **`10 / 18` (`55.6%`)** and gated `groq:openai/gpt-oss-120b` scored **`14 / 18` (`77.8%`)** (`0.0%` fallback, `100%` evidence validity, `1,845 ms` mean latency, `$0.0067` total cost). The gate lifted `no_incident` from `0/3` to `3/3`, while Groq still scored `0 / 3` on `unclear` abstention (`rules_only` scored `2 / 3`).

3. **Payment State, Worker Automation & Safety (`37 passed`):**
   - Paid recovery links (`payment_link.paid` / `payment.captured` with `#<link>` or `<order_id>_s<step>`) map back through `actions` to close the **original** order rather than creating a duplicate order.
   - Background worker loop drains queued webhooks, schedules delayed recovery (`step=1`) + 12h follow-up (`step=2`), re-queues `HOLD_UNTIL_RESOLUTION` (30m) and `DEFER_QUIET_HOURS` (`09:00 IST`), and automatically runs statistical detection to open and resolve incidents.
   - Approvals re-check real wall-clock quiet hours (21:00–09:00 IST) and the 48-hour recovery window, and override uncertainty (`unclear`) only—never payment, consent, limit, or quiet-hours rules.
   - Non-dev startup refuses built-in default admin/simulator keys; `reject` rejects non-pending actions.

## Limitations

- Recovery results come from a simulator with assumed customer behaviour. They are not real merchant outcomes.
- Customer messages are simulated.
- Live webhook delivery from Razorpay has not yet been verified.
- The AI comparison uses 18 cases written by the author. Groq scored 14 and the rules 10, but Groq got none of the 3 `"unclear"` cases right.
- The scope is one merchant and UPI one-time payments.
- Incidents found by the app's own detector may not close without later traffic.
- An order held for over 6 hours goes to merchant review, even if the incident ends later.

## Quickstart

### 1. Backend & Tests
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pytest -v
```

### 2. Run API (with Background Worker) + Dashboard Locally
```powershell
# Terminal 1: FastAPI backend + background job worker
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --port 8000

# Terminal 2: React/Vite dashboard
cd frontend
npm.cmd install
npm.cmd run dev
```
Open `http://localhost:5173`, enter your `ADMIN_API_KEY` and `SIMULATOR_API_KEY` from `.env`, and click **Seed Demo Incident**.

### 3. One-Command Docker Stack (PostgreSQL + API + Frontend)
```powershell
docker compose up --build
```

### 4. Reproducible Evaluation Scripts
```powershell
.\.venv\Scripts\python.exe -m evaluation.run_phase4_dev
.\.venv\Scripts\python.exe -m evaluation.run_phase5_heldout
.\.venv\Scripts\python.exe -m evaluation.run_groq_benchmark v2
```

## Documentation
- [Phase 1 Razorpay Test Mode Findings](docs/phase1_findings.md)
- [Architecture](docs/architecture.md)
- [API Contracts](docs/api-contracts.md)
- [Threat Model](docs/threat-model.md)
- [5-Minute Demo Script](docs/demo-script.md)
