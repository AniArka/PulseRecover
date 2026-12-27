# PulseRecover

**Incident-aware recovery for failed UPI one-time payments**  
*Razorpay AI Buildathon — Track 03: AI Revenue Recovery*

> **Demo & Verification Disclosure:** Uses Razorpay Test Mode for Standard Payment Link, Downtime API, and signed HTTPS webhook delivery verification (`payment.failed`, `payment.captured`, `payment_link.paid` verified end-to-end through an HTTPS tunnel, mapping a paid recovery link back to close the original order), synthetic traffic/incident simulation for reproducible policy comparisons, and simulated customer notification delivery. No live customer money moves and no production messages are sent. Signed webhook ingestion, background worker execution, hold/quiet-hours re-queuing, step-2 follow-ups, incident auto-resolution, plain-English explanations, One-Order Story View, and link-to-order reconciliation are verified via automated tests (`44 passed`).

## What We Measured (Including What Broke)

1. **`D_hold_until_resolution` (Live Default) vs. `D_offer_alt` (30 Unseen Held-Out Seeds, `HELD_OUT_SEEDS = 101..130`):**
   - **`D_hold_until_resolution` (live executor default):** Holds affected-segment orders until the incident resolves, then resumes Standard Payment Link recovery. Gains **`+₹40.98`** per eligible failed order over Policy C (95% CI `[+₹37.89, +₹44.07]`), cutting wasted nudges from `903.0` (C) to `28.5` (`874.4` avoided/run, 95% CI `[847.1, 901.7]`), with `0` unsafe actions.
   - **`D_offer_alt` (immediate alternative-offer variant):** Offers a 50%-acceptance alternative immediately during an active incident. Gains **`+₹15.06`** per eligible failed order over Policy C (95% CI `[+₹12.01, +₹18.12]`), with `874.4` wasted nudges avoided/run and `0` unsafe actions. On 3–4 hour outages with a 6-hour willingness half-life, spending the first contact budget on a 50%-acceptance alternative underperforms holding for full-rail recovery.
   - **Live default aligned:** Both the recovery executor and `/dev/simulator/seed-demo` use **`D_hold_until_resolution`** by default and automatically re-queue 30-minute rechecks so held orders resume once the incident resolves.
   - **Detector metrics (strict 1-to-1 matching with `bank` + `vpa_handle` checks, 30 held-out seeds):** Precision **`66.0%`** (`0.6595`, `66` FPs from multi-handle detections on broadcast UPI incidents), Recall (all) **`84.7%`**, Recall (detectable) **`88.7%`**, mean detection delay **`12.3 min`**.
   - **Dev-seed sensitivity sweeps (`DEV_SEEDS = 1..10`, kept strictly separate from held-out seeds in [phase4_dev_report.json](file:///d:/Razorpay/evaluation/reports/phase4_dev_report.json)):**
     - `alternative_acceptance = 0.10`: `D_offer_alt` **`-₹23.83`** vs. `D_hold_until_resolution` **`+₹41.09`**
     - `mild_degradation = 0.60`: `D_offer_alt` **`-₹21.54`** vs. `D_hold_until_resolution` **`+₹3.21`**
     - `fast_decay_1h` (willingness half-life `1h`): `D_offer_alt` **`+₹18.34`** vs. `D_hold_until_resolution` **`-₹5.41`**

2. **Live Groq (`openai/gpt-oss-120b`) vs. Rules-Only Investigator (Offline Constructed Suites):**
   - **Run 1 (`hard_incidents_18`, pre-LLM gate disabled):** **`10 / 18` (`55.6%`) tie** between `rules_only` (`0.04 ms`, `$0.00`) and `groq:openai/gpt-oss-120b` (`4,212 ms`, `$0.0084`, `5.6%` fallback). Groq scored `0 / 6` on `no_incident` and `unclear` (`rules_only` scored `5 / 6`).
   - **Run 2 (`hard_incidents_v2_18`, pre-LLM statistical gate enabled):** `rules_only` scored **`10 / 18` (`55.6%`)** vs. gated `groq:openai/gpt-oss-120b` **`14 / 18` (`77.8%`)** (`0.0%` fallback, `100%` evidence validity, `1,845 ms` mean latency, `$0.0067` total cost). Operational breakdown:
     - **False-incident declarations (`no_incident` → active cause):** `0 / 3` (`0.0%`) for both (via deterministic pre-gate).
     - **Missed incidents (active → `no_incident`):** `0 / 12` (`0.0%`) for both.
     - **`unclear` abstention vs. failure-to-abstain:** `rules_only` `2 / 3` recall (`33.3%` fail-to-abstain; `7 / 15 = 46.7%` unnecessary abstentions) vs. Groq **`0 / 3` recall (`100.0%` failure-to-abstain; `0 / 15` unnecessary abstentions)**.
   - **60-Case Stress Suite (`hard_incidents_v3_60`, 10 cases per class, pre-LLM gate enabled):** Completed in [groq_vs_rules_v3.json](file:///d:/Razorpay/evaluation/reports/groq_vs_rules_v3.json):
     - **`rules_only`:** **`31 / 60` (`51.7%`)** overall accuracy (`0.03 ms`, `$0.00`), **`0 / 10` (`0.0%`)** false-incident declarations, **`0 / 40` (`0.0%`)** missed incidents, **`5 / 10` (`50.0%`)** `unclear` abstention recall (`80.0%` `human_review_required`, `50.0%` failure-to-abstain, `24 / 50 = 48.0%` unnecessary abstentions).
     - **Gated `groq:openai/gpt-oss-120b`:** **`51 / 60` (`85.0%`)** overall accuracy (`5,983 ms` mean latency, `$0.0223` total cost, `1.67%` fallback from 1 HTTP error on `v3_inc_57`, `100%` evidence validity): **`40 / 40` (`100%`)** across the 4 incident causes, **`0 / 10` (`0.0%`)** false-incident declarations (`10 / 10` caught by the pre-LLM gate), **`0 / 40` (`0.0%`)** missed incidents, **`0 / 50` (`0.0%`)** unnecessary abstentions, and **`1 / 10` (`10.0%`)** `unclear` abstention recall (`90.0%` failure-to-abstain; `30.0%` `human_review_required`, with the lone `unclear` prediction coming from `rules_fallback` on `v3_inc_57`).

3. **Payment State, Worker Automation & Safety (`44 passed`):**
   - Deterministic policy engine evaluates rules `1..19` in unique priority order matching execution order.
   - Paid recovery links (`payment_link.paid` / `payment.captured` with `#<link>` or `<order_id>_s<step>`) map back through `actions` to close the **original** order rather than creating a duplicate order.
   - Background worker loop drains queued webhooks, schedules delayed recovery (`step=1`) + 12h follow-up (`step=2`), re-queues `HOLD_UNTIL_RESOLUTION` (30m) and `DEFER_QUIET_HOURS` (`09:00 IST`), and automatically runs statistical detection to open and resolve incidents.
   - Approvals re-check real wall-clock quiet hours (21:00–09:00 IST) and the 48-hour recovery window, and override uncertainty (`unclear`) only—never payment, consent, limit, or quiet-hours rules.
   - Non-dev startup refuses built-in default admin/simulator keys; `reject` rejects non-pending actions.

## Limitations

- Recovery results come from a simulator with assumed customer behaviour. They are not real merchant outcomes.
- Customer messages are simulated.
- Live webhook delivery was verified in Razorpay **Test Mode** over an HTTPS tunnel (`payment.failed` → quiet-hours hold, and `payment.captured` + `payment_link.paid` → original order closed as `paid`); production Live Mode money movement has not been exercised.
- The investigator comparison uses synthetic suites constructed offline (not external production annotations): on the 60-case `v3` suite, gated Groq (`openai/gpt-oss-120b`) scored `51/60` (`85.0%`) vs `rules_only` `31/60` (`51.7%`), driven by `40/40` on structured/text causes and `10/10` on pre-gated `no_incident` cases, while still failing to abstain on `unclear` cases (`1/10` `unclear` recall, `90.0%` failure-to-abstain, with the only `unclear` output coming from `rules_fallback`). This shows the pre-LLM statistical gate prevents false alarms and Groq extracts text causes well, not that the LLM knows when to abstain safely without deterministic guardrails.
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
.\.venv\Scripts\python.exe -m evaluation.run_groq_benchmark v3
```

## Documentation
- [Phase 1 Razorpay Test Mode Findings](docs/phase1_findings.md)
- [Architecture](docs/architecture.md)
- [API Contracts](docs/api-contracts.md)
- [Threat Model](docs/threat-model.md)
- [5-Minute Demo Script](docs/demo-script.md)
