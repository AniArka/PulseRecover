# PulseRecover

**Incident-aware recovery for failed UPI one-time payments**  
*Razorpay AI Buildathon — Track 03: AI Revenue Recovery*

> **Demo & Verification Disclosure:** Uses Razorpay Test Mode for Standard Payment Link and Downtime API verification, synthetic traffic/incident simulation for reproducible policy comparisons, and simulated customer notification delivery. No live customer money moves and no production messages are sent. Live Razorpay webhook delivery through a public HTTPS tunnel is awaiting webhook secret/tunnel registration; signed webhook ingestion, background worker execution, and link-to-order reconciliation are verified via automated replay and E2E tests.

## What We Measured (Including What Broke)

1. **Holding vs. Alternative-Method Offers (30 Unseen Seeds, `HELD_OUT_SEEDS = 101..130`):**
   - **Policy D (immediate alternative offer on active incident) vs. Policy C (cause-aware baseline):** **`+₹15.10`** per eligible failed order (95% CI `[+₹12.03, +₹18.16]`), cutting wasted nudges from `903.0` (C) to `28.5` (D) (`874.4` avoided/run, 95% CI `[847.1, 901.7]`), with `0` unsafe actions.
   - **What we discovered (`D_no_alt`):** Policy D **without** the immediate alternative offer (holding until the incident resolves) gains **`+₹42.61`** per eligible order over C (95% CI `[+₹39.58, +₹45.64]`). On 3–4 hour outages with a 6-hour willingness half-life, spending the first contact budget on a 50%-acceptance alternative underperforms holding for full-rail recovery. Because of this measured result, the live executor **holds by default during active incidents** unless an alternative offer is explicitly enabled.
   - **Failure regimes where D loses to C:** `alternative_acceptance = 0.10` → **`-₹23.93`** per eligible order; mild degradation (`degraded_route_success = 0.60`) → **`-₹22.27`**.

2. **Live Groq (`openai/gpt-oss-120b`) vs. Rules-Only Investigator (18 Independent Hard Cases):**
   - **Overall tie at `55.6%` (`10 / 18`):** `rules_only` (`0.04 ms`, `$0.00`) vs. `groq:openai/gpt-oss-120b` (`4,212 ms`, `$0.0084`, `5.6%` fallback rate, `100%` verified evidence-ID validity).
   - **Why both are needed:** Groq correctly diagnosed `10 / 11` non-rate-limited concrete incidents by reading messy text descriptions (vs. `5 / 12` for `rules_only`), **but scored `0 / 6` on `no_incident` false alarms and `unclear` abstentions** (vs. `5 / 6` for `rules_only`), ignoring low-sample / low-effect guards. This empirically supports keeping statistical gating and recovery authorization strictly deterministic.

3. **Payment State & Safety Guarantees (`33 passed`):**
   - Paid recovery links (`payment_link.paid` / `payment.captured` with `#<link>` or `<order_id>_s<step>`) map back through `actions` to close the **original** order rather than creating a duplicate order.
   - Background worker loop drains queued webhook events and automatically schedules delayed recovery jobs (`schedule_recovery`) using persisted incident diagnosis.
   - Approvals re-check real wall-clock quiet hours (21:00–09:00 IST) and the 48-hour recovery window.
   - Non-dev startup refuses built-in default admin/simulator keys; `reject` rejects non-pending actions; `/api/incidents/detect` deduplicates and uses `provider_updated_at`.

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
Open `http://localhost:5173`, enter your `ADMIN_API_KEY` and `SIMULATOR_API_KEY` from `.env`, and click **Seed Demo Incident** to generate real baseline + spike attempts, run the statistical detector and Groq investigator, and inspect the recovery queue.

### 3. One-Command Docker Stack (PostgreSQL + API + Frontend)
```powershell
docker compose up --build
```

### 4. Reproducible Evaluation Scripts
```powershell
.\.venv\Scripts\python.exe -m evaluation.run_phase4_dev
.\.venv\Scripts\python.exe -m evaluation.run_phase5_heldout
.\.venv\Scripts\python.exe -m evaluation.run_groq_benchmark
```

## Documentation
- [Phase 1 Razorpay Test Mode Findings](docs/phase1_findings.md)
- [Architecture](docs/architecture.md)
- [API Contracts](docs/api-contracts.md)
- [Threat Model](docs/threat-model.md)
- [5-Minute Demo Script](docs/demo-script.md)
