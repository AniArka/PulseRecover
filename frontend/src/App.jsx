import { useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

const API_BASE = import.meta.env.VITE_API_BASE || "";

const TABS = [
  { id: "overview", label: "1. Overview" },
  { id: "incidents", label: "2. Incident Centre" },
  { id: "detail", label: "3. Incident Detail" },
  { id: "queue", label: "4. Recovery Queue" },
  { id: "audit", label: "5. Audit Timeline" },
  { id: "story", label: "6. Order Story" },
];

export default function App() {
  const [tab, setTab] = useState("overview");
  const [adminKey, setAdminKey] = useState(() => sessionStorage.getItem("pr_admin_key") || "");
  const [simKey, setSimKey] = useState(() => sessionStorage.getItem("pr_sim_key") || "");
  const [metrics, setMetrics] = useState(null);
  const [incidents, setIncidents] = useState([]);
  const [selectedIncident, setSelectedIncident] = useState(null);
  const [selectedOrderTimeline, setSelectedOrderTimeline] = useState(null);
  const [orderLookupId, setOrderLookupId] = useState("");
  const [actions, setActions] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function apiFetch(path, options = {}) {
    const headers = {
      "Content-Type": "application/json",
      "X-Admin-Key": adminKey,
      "X-Simulator-Key": simKey,
      ...(options.headers || {}),
    };
    const resp = await fetch(`${API_BASE}${path}`, { ...options, headers });
    if (!resp.ok) {
      const txt = await resp.text();
      throw new Error(`HTTP ${resp.status}: ${txt}`);
    }
    return resp.json();
  }

  async function loadAll() {
    setError("");
    try {
      const [m, incs, acts, logs] = await Promise.all([
        apiFetch("/api/metrics"),
        apiFetch("/api/incidents"),
        apiFetch("/api/recovery-actions"),
        apiFetch("/api/audit-log"),
      ]);
      setMetrics(m);
      setIncidents(incs);
      setActions(acts);
      setAuditLogs(logs);
      if (incs.length > 0 && !selectedIncident) {
        const detail = await apiFetch(`/api/incidents/${incs[0].id}`);
        setSelectedIncident(detail);
      }
    } catch (e) {
      setError(e.message);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function openOrderStory(orderId) {
    if (!orderId) return;
    setError("");
    try {
      const tl = await apiFetch(`/api/orders/${orderId}/timeline`);
      setSelectedOrderTimeline(tl);
      setOrderLookupId(orderId);
      setTab("story");
    } catch (e) {
      setError(e.message);
    }
  }

  async function openIncidentDetail(id) {
    setError("");
    try {
      const detail = await apiFetch(`/api/incidents/${id}`);
      setSelectedIncident(detail);
      setTab("detail");
    } catch (e) {
      setError(e.message);
    }
  }

  async function runInvestigation(id) {
    setBusy(true);
    setError("");
    try {
      await apiFetch(`/api/incidents/${id}/investigate`, { method: "POST" });
      await openIncidentDetail(id);
      await loadAll();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSeedDemo() {
    setBusy(true);
    setError("");
    try {
      await apiFetch("/dev/simulator/seed-demo", { method: "POST" });
      await loadAll();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleKillSwitch() {
    if (!metrics?.live) return;
    setBusy(true);
    setError("");
    try {
      await apiFetch("/api/recovery/kill-switch", {
        method: "POST",
        body: JSON.stringify({ enabled: !metrics.live.kill_switch_enabled }),
      });
      await loadAll();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleActionDecision(id, decision) {
    setBusy(true);
    setError("");
    try {
      await apiFetch(`/api/recovery-actions/${id}/${decision}`, { method: "POST" });
      await loadAll();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  const live = metrics?.live;
  const evalPolicies = metrics?.evaluation?.policies;
  const chartData = evalPolicies
    ? ["A", "B", "C", "D_offer_alt", "D_no_downtime", "D_hold_until_resolution"]
        .filter((k) => Boolean(evalPolicies[k]))
        .map((k) => ({
          policy: k === "D_hold_until_resolution" ? "D_hold (live default)" : k,
          recoveredInr: Number(evalPolicies[k]?.recovered_inr_per_eligible?.mean?.toFixed(2) || 0),
          wastedNudges: Number(evalPolicies[k]?.wasted_nudges?.mean?.toFixed(1) || 0),
        }))
    : [];

  return (
    <div className="layout">
      <header className="topbar">
        <div className="brand">
          <h1>PulseRecover</h1>
          <p>Incident-aware recovery for failed UPI payments (Demo / Test Mode)</p>
        </div>
        <div className="controls">
          <input
            className="key-input"
            type="password"
            value={adminKey}
            onChange={(e) => {
              setAdminKey(e.target.value);
              sessionStorage.setItem("pr_admin_key", e.target.value);
            }}
            placeholder="Admin Key"
            title="X-Admin-Key"
          />
          <input
            className="key-input"
            type="password"
            value={simKey}
            onChange={(e) => {
              setSimKey(e.target.value);
              sessionStorage.setItem("pr_sim_key", e.target.value);
            }}
            placeholder="Simulator Key"
            title="X-Simulator-Key"
          />
          <button onClick={loadAll} disabled={busy}>Refresh</button>
          <button className="primary" onClick={handleSeedDemo} disabled={busy}>
            Seed Demo Incident
          </button>
          <button
            className={live?.kill_switch_enabled ? "ok" : "danger"}
            onClick={handleKillSwitch}
            disabled={busy || !live}
          >
            {live?.kill_switch_enabled ? "Kill Switch: ON (Resume)" : "Kill Switch: OFF (Pause All)"}
          </button>
        </div>
      </header>

      <nav className="tabs">
        {TABS.map((t) => (
          <button
            key={t.id}
            className={`tab ${tab === t.id ? "active" : ""}`}
            onClick={() => setTab(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>

      {error && <div className="error-banner">{error}</div>}

      {tab === "overview" && (
        <>
          <section className="grid">
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> Total Attempts</div>
              <div className="card-value">{live?.total_attempts ?? "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> Failure Rate</div>
              <div className="card-value">{live ? `${(live.failure_rate * 100).toFixed(1)}%` : "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge stat">SIGNAL</span> Open Incidents</div>
              <div className="card-value">{live?.open_incidents ?? "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> Affected Orders</div>
              <div className="card-value">{live?.affected_orders ?? "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> At-Risk GMV</div>
              <div className="card-value">{live ? `₹${live.at_risk_gmv_inr.toLocaleString()}` : "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> Recovered GMV</div>
              <div className="card-value">{live ? `₹${live.recovered_gmv_inr.toLocaleString()}` : "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge fact">VERIFIED</span> Messages Sent</div>
              <div className="card-value">{live?.messages_sent ?? "—"}</div>
            </div>
            <div className="card">
              <div className="card-label"><span className="badge pending">ACTION</span> Pending Approvals</div>
              <div className="card-value">{live?.pending_approvals ?? "—"}</div>
            </div>
          </section>

          {metrics?.evaluation && (
            <div className="split">
              <div className="card">
                <h3>30-Seed Held-Out Evaluation: Recovered ₹ / Eligible Order</h3>
                <ResponsiveContainer width="100%" height={260}>
                  <BarChart data={chartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#253158" />
                    <XAxis dataKey="policy" stroke="#9aa7c7" />
                    <YAxis stroke="#9aa7c7" />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="recoveredInr" name="Recovered ₹/eligible" fill="#4f8cff" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
              <div className="card">
                <h3>30-Seed Held-Out Evaluation: Wasted Nudges / Run</h3>
                <ResponsiveContainer width="100%" height={260}>
                  <BarChart data={chartData}>
                    <CartesianGrid strokeDasharray="3 3" stroke="#253158" />
                    <XAxis dataKey="policy" stroke="#9aa7c7" />
                    <YAxis stroke="#9aa7c7" />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="wastedNudges" name="Wasted nudges" fill="#f59e0b" />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
          )}
        </>
      )}

      {tab === "incidents" && (
        <div className="card">
          <h3>Incident Centre</h3>
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Status</th>
                <th>Segment Provenance</th>
                <th>Signals</th>
                <th>Started</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {incidents.map((inc) => (
                <tr key={inc.id}>
                  <td>{inc.id}</td>
                  <td><span className={`badge ${inc.status === "open" ? "danger" : "fact"}`}>{inc.status}</span></td>
                  <td><code>{JSON.stringify(inc.segment)}</code></td>
                  <td>{(inc.evidence?.signal_types || []).map((s) => (
                    <span key={s} className="badge stat" style={{ marginRight: 4 }}>{s}</span>
                  ))}</td>
                  <td>{new Date(inc.started_at).toLocaleString()}</td>
                  <td>
                    <button onClick={() => openIncidentDetail(inc.id)}>Detail</button>{" "}
                    <button className="primary" onClick={() => runInvestigation(inc.id)} disabled={busy}>
                      Investigate
                    </button>
                  </td>
                </tr>
              ))}
              {incidents.length === 0 && (
                <tr><td colSpan={6}>No incidents yet. Click "Seed Demo Incident" to simulate one.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}

      {tab === "detail" && (
        <div className="split">
          <div className="card">
            <h3><span className="badge fact">VERIFIED FACTS</span> Incident & Affected Orders</h3>
            {selectedIncident ? (
              <>
                <p><strong>ID:</strong> {selectedIncident.incident.id} ({selectedIncident.incident.status})</p>
                <p><strong>Segment:</strong> <code>{JSON.stringify(selectedIncident.incident.segment)}</code></p>
                <h4>Affected Orders ({selectedIncident.affected_orders.length})</h4>
                <table>
                  <thead><tr><th>Order</th><th>Amount</th><th>Status</th><th>Recovery</th></tr></thead>
                  <tbody>
                    {selectedIncident.affected_orders.map((o) => (
                      <tr key={o.id}>
                        <td>
                          <button className="link-btn" onClick={() => openOrderStory(o.id)}>
                            {o.id}
                          </button>
                        </td>
                        <td>₹{(o.amount / 100).toFixed(2)}</td>
                        <td>{o.status}</td>
                        <td>{o.recovery_status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            ) : <p>Select an incident from Incident Centre.</p>}
          </div>

          <div className="card">
            <h3><span className="badge ai">AI HYPOTHESIS</span> Investigation & Evidence</h3>
            {selectedIncident?.incident?.evidence?.investigation ? (() => {
              const inv = selectedIncident.incident.evidence.investigation;
              const out = inv.output || {};
              const confPct = Math.round((out.confidence || 0) * 100);
              const modeLabel =
                inv.classifier_mode === "llm"
                  ? `LIVE LLM · ${inv.model_version}`
                  : inv.classifier_mode === "rules_fallback"
                  ? `RULES FALLBACK · ${inv.model_version}`
                  : `RULES ONLY · ${inv.model_version}`;
              return (
                <div className="hyp-box">
                  <div className="hyp-header">
                    <span className="hyp-cause">{out.cause}</span>
                    <span className={`badge ${inv.classifier_mode === "llm" ? "ai" : "pending"}`}>
                      {modeLabel}
                    </span>
                  </div>

                  <div className="card-label">
                    Confidence: <strong>{confPct}%</strong> &middot; Advisory Hint:{" "}
                    <code>{out.recommended_hint}</code> (policy engine decides)
                  </div>
                  <div className="conf-bar-wrap">
                    <div className="conf-bar-fill" style={{ width: `${confPct}%` }} />
                  </div>

                  <div className="card-label">
                    Verified Supporting Evidence ({(out.supporting_evidence_ids || []).length}):
                  </div>
                  <div className="pill-row">
                    {(out.supporting_evidence_ids || []).map((evId) => (
                      <span key={evId} className="badge fact">{evId}</span>
                    ))}
                  </div>

                  {(out.contradictory_evidence_ids || []).length > 0 && (
                    <>
                      <div className="card-label">Contradictory Evidence:</div>
                      <div className="pill-row">
                        {out.contradictory_evidence_ids.map((evId) => (
                          <span key={evId} className="badge danger">{evId}</span>
                        ))}
                      </div>
                    </>
                  )}

                  {(out.unknowns || []).length > 0 && (
                    <>
                      <div className="card-label">Unknowns:</div>
                      <div className="pill-row">
                        {out.unknowns.map((u) => (
                          <span key={u} className="badge pending">{u}</span>
                        ))}
                      </div>
                    </>
                  )}

                  {inv.fallback_reason && (
                    <div className="card-label" style={{ color: "#fcd34d" }}>
                      Fallback reason: <code>{inv.fallback_reason}</code>
                    </div>
                  )}

                  <div className="telemetry">
                    <div><span>Tool Calls</span><strong>{inv.tool_calls_used} / 6</strong></div>
                    <div><span>Latency</span><strong>{Math.round(inv.latency_ms)} ms</strong></div>
                    <div><span>Est. Cost</span><strong>${Number(inv.estimated_cost_usd || 0).toFixed(6)}</strong></div>
                    <div>
                      <span>Human Review</span>
                      <strong>{out.human_review_required ? "Required" : "No"}</strong>
                    </div>
                    <div>
                      <span>Evidence Valid</span>
                      <strong>{inv.evidence_valid ? "Verified" : "Rejected"}</strong>
                    </div>
                  </div>

                  <details className="raw-json">
                    <summary>Show raw investigation JSON</summary>
                    <pre>{JSON.stringify(inv, null, 2)}</pre>
                  </details>
                </div>
              );
            })() : (
              <div>
                <p>Not investigated yet.</p>
                {selectedIncident && (
                  <button
                    className="primary"
                    onClick={() => runInvestigation(selectedIncident.incident.id)}
                    disabled={busy}
                  >
                    Run Read-Only Investigator
                  </button>
                )}
              </div>
            )}
            <h4><span className="badge stat">STATISTICAL SIGNAL</span> Evidence Snapshot</h4>
            <pre>{JSON.stringify(selectedIncident?.incident?.evidence?.stats || selectedIncident?.incident?.evidence || {}, null, 2)}</pre>
          </div>
        </div>
      )}

      {tab === "queue" && (
        <div className="card">
          <h3>Recovery Queue & Approvals</h3>
          <table>
            <thead>
              <tr>
                <th>Order</th>
                <th>Status</th>
                <th>Why (Plain English)</th>
                <th>Link</th>
                <th>Operator Control</th>
              </tr>
            </thead>
            <tbody>
              {actions.map((a) => (
                <tr key={a.id}>
                  <td>
                    <button className="link-btn" onClick={() => openOrderStory(a.order_id)}>
                      {a.order_id}
                    </button>
                    <div className="card-label">
                      step {a.step}
                      {a.order_amount ? ` · ₹${(a.order_amount / 100).toFixed(2)}` : ""}
                    </div>
                  </td>
                  <td>
                    <span className={`badge ${a.status === "pending_approval" ? "pending" : a.status === "sent" ? "fact" : a.status === "held" ? "stat" : "danger"}`}>
                      {a.status}
                    </span>
                    {a.order_status === "paid" && (
                      <div style={{ marginTop: 4 }}>
                        <span className="badge fact">order paid</span>
                      </div>
                    )}
                  </td>
                  <td>
                    <div>
                      {a.plain_why || a.decision_reason}
                      {a.order_status === "paid" ? " Order is now paid." : ""}
                    </div>
                    <details className="raw-json">
                      <summary>Details</summary>
                      <div className="card-label">Action: <code>{a.id}</code></div>
                      <div className="card-label">Rule: <code>{a.decision_reason}</code></div>
                    </details>
                  </td>
                  <td>
                    {a.link_id ? (
                      a.link_url ? (
                        <a href={a.link_url} target="_blank" rel="noreferrer" style={{ color: "#60a5fa" }}>
                          {a.link_id}
                        </a>
                      ) : (
                        a.link_id
                      )
                    ) : (
                      "—"
                    )}
                  </td>
                  <td>
                    {a.status === "pending_approval" ? (
                      <>
                        <button className="ok" onClick={() => handleActionDecision(a.id, "approve")} disabled={busy}>Approve</button>{" "}
                        <button className="danger" onClick={() => handleActionDecision(a.id, "reject")} disabled={busy}>Reject</button>
                      </>
                    ) : "—"}
                  </td>
                </tr>
              ))}
              {actions.length === 0 && <tr><td colSpan={5}>No recovery actions queued yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "audit" && (
        <div className="card">
          <h3>Audit Timeline</h3>
          <table>
            <thead>
              <tr>
                <th>Time</th>
                <th>Actor</th>
                <th>Object</th>
                <th>Decision</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {auditLogs.map((l) => (
                <tr key={l.id}>
                  <td>{new Date(l.time).toLocaleString()}</td>
                  <td>{l.actor}</td>
                  <td>{l.object_type}:{l.object_id}</td>
                  <td><code>{l.decision}</code></td>
                  <td>{l.reason}</td>
                </tr>
              ))}
              {auditLogs.length === 0 && <tr><td colSpan={5}>No audit entries yet.</td></tr>}
            </tbody>
          </table>
        </div>
      )}

      {tab === "story" && (
        <div className="card">
          <div className="hyp-header">
            <h3 style={{ margin: 0 }}>One-Order Story</h3>
            <div className="controls">
              <input
                className="key-input"
                style={{ width: 220 }}
                value={orderLookupId}
                onChange={(e) => setOrderLookupId(e.target.value)}
                placeholder="Order ID (ord_...)"
              />
              <button className="primary" onClick={() => openOrderStory(orderLookupId)} disabled={busy || !orderLookupId}>
                Load Story
              </button>
            </div>
          </div>

          {actions.length > 0 && (
            <div className="pill-row">
              {actions.slice(0, 6).map((a) => (
                <button key={a.id} onClick={() => openOrderStory(a.order_id)}>
                  {a.order_id} ({a.status})
                </button>
              ))}
            </div>
          )}

          {selectedOrderTimeline ? (
            <>
              <p>
                <strong>Order:</strong> <code>{selectedOrderTimeline.order.id}</code> &middot;{" "}
                <strong>Amount:</strong> ₹{(selectedOrderTimeline.order.amount / 100).toFixed(2)} &middot;{" "}
                <strong>Status:</strong>{" "}
                <span className={`badge ${selectedOrderTimeline.order.status === "paid" ? "fact" : "pending"}`}>
                  {selectedOrderTimeline.order.status}
                </span>{" "}
                &middot; <strong>Recovery:</strong> {selectedOrderTimeline.order.recovery_status}
              </p>

              <div className="story-list">
                {(selectedOrderTimeline.story || []).map((step, i) => (
                  <div className="story-step" key={i}>
                    <div className="story-head">
                      <span className="story-time">{step.time_ist}</span>
                      <span
                        className={`badge ${
                          step.label === "Paid"
                            ? "fact"
                            : step.label === "Failed" || step.label === "Stopped" || step.label === "Late Failure Blocked"
                            ? "danger"
                            : step.label === "Needs Review"
                            ? "pending"
                            : "stat"
                        }`}
                      >
                        {step.label}
                      </span>
                      <span className={`badge ${step.origin === "real_test_mode" ? "fact" : "ai"}`}>
                        {step.origin === "real_test_mode" ? "Real (Test Mode)" : "Simulated"}
                      </span>
                    </div>
                    <div className="story-summary">{step.summary}</div>
                    <details className="raw-json">
                      <summary>Details</summary>
                      <pre>{JSON.stringify(step.details, null, 2)}</pre>
                    </details>
                  </div>
                ))}
              </div>

              <details className="raw-json" style={{ marginTop: 12 }}>
                <summary>Show full raw timeline JSON</summary>
                <pre>{JSON.stringify(selectedOrderTimeline, null, 2)}</pre>
              </details>
            </>
          ) : (
            <p>Select an order from Incident Detail or Recovery Queue, or paste an Order ID above.</p>
          )}
        </div>
      )}
    </div>
  );
}
