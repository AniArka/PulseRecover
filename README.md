# PulseRecover

**Incident-aware recovery for failed UPI one-time payments**  
*Razorpay AI Buildathon — Track 03: AI Revenue Recovery*

> **Demo Disclosure:** Uses Razorpay Test Mode for Standard Payment Link verification, synthetic traffic/incident simulation for reproducible policy comparisons, and simulated customer notification delivery. No live customer money moves and no production messages are sent.

## What PulseRecover Proves
1. **Correct payment & order state:** Monotonic reconciliation (`CAPTURED` cannot be regressed by late `FAILED` webhooks; ambiguous states block contact).
2. **Fewer wasted recovery messages:** Across 30 unseen held-out simulation seeds (`HELD_OUT_SEEDS = 101..130`), Policy D cuts wasted nudges from `903.0` (Policy C) to `28.5` (`874.4` avoided/run, 95% CI `[847.1, 901.7]`).
3. **Measurable uplift over a strong cause-aware baseline (Policy C):** `D − C = +₹15.10` per eligible failed order (95% CI `[+₹12.03, +₹18.16]`), and holding until resolution (`D_no_alt − C`) achieves `+₹42.61` (95% CI `[+₹39.58, +₹45.64]`), with `0` unsafe actions. We also report failure regimes where D loses to C (`alternative_acceptance = 0.10` → `-₹23.93`; `degraded_route_success = 0.60` → `-₹22.27`).
4. **Complete explainable audit trail:** Every state transition, incident detection, bounded AI/rules diagnosis, policy decision, approval, and link action is recorded in `audit_log`.

## Quickstart

### 1. Backend & Tests
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m pytest -v
```

### 2. Run API + Dashboard Locally
```powershell
# Terminal 1: FastAPI backend
.\.venv\Scripts\python.exe -m uvicorn backend.app.main:app --reload --port 8000

# Terminal 2: React/Vite dashboard
cd frontend
npm.cmd install
npm.cmd run dev
```
Open `http://localhost:5173` and click **Seed Demo Incident** to explore the 5-screen workflow.

### 3. One-Command Docker Stack (PostgreSQL + API + Frontend)
```powershell
docker compose up --build
```

### 4. Reproducible Evaluation Scripts
```powershell
.\.venv\Scripts\python.exe -m evaluation.run_phase4_dev
.\.venv\Scripts\python.exe -m evaluation.investigator_benchmark
.\.venv\Scripts\python.exe -m evaluation.run_phase5_heldout
```

## Documentation
- [Phase 1 Razorpay Test Mode Findings](docs/phase1_findings.md)
- [Architecture](docs/architecture.md)
- [API Contracts](docs/api-contracts.md)
- [Threat Model](docs/threat-model.md)
- [5-Minute Demo Script](docs/demo-script.md)
