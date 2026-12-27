import { useEffect, useMemo, useState } from "react";
import {
  AlertCircle,
  ArrowLeft,
  Ban,
  CheckCircle2,
  ChevronLeft,
  ChevronRight,
  Clock,
  Cpu,
  ExternalLink,
  KeyRound,
  LayoutDashboard,
  ListChecks,
  Pause,
  Play,
  RefreshCw,
  Route,
  ScrollText,
  Send,
  Settings,
  ShieldAlert,
  Sparkles,
  TriangleAlert,
  XCircle,
} from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";

const API_BASE = import.meta.env.VITE_API_BASE || "";

const NAV_ITEMS = [
  { id: "overview", label: "Overview", icon: LayoutDashboard },
  { id: "incidents", label: "Incidents", icon: TriangleAlert },
  { id: "queue", label: "Recovery Queue", icon: ListChecks },
  { id: "story", label: "Order Story", icon: Route },
  { id: "audit", label: "Audit Log", icon: ScrollText },
];

const POLICY_LABELS = {
  A: "No recovery (A)",
  B: "Fixed delay (B)",
  C: "Cause-aware (C)",
  D_offer_alt: "Offer alternative (D)",
  D_no_downtime: "No downtime signal",
  D_hold_until_resolution: "Hold until resolved (default)",
};

const CAUSE_LABELS = {
  bank_degradation: "Bank degradation",
  upi_flow_degradation: "UPI flow degradation",
  merchant_integration_error: "Merchant integration error",
  customer_side_spike: "Customer-side failure spike",
  no_incident: "No active incident",
  unclear: "Unclear or conflicting signals",
};

function formatIst(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const formatted = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(d);
  return `${formatted} IST`;
}

function formatRelative(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const diffSec = Math.round((Date.now() - d.getTime()) / 1000);
  if (diffSec < 0) return "scheduled";
  if (diffSec < 60) return "just now";
  const mins = Math.floor(diffSec / 60);
  if (mins < 60) return `${mins}m ago`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `${hrs}h ago`;
  const days = Math.floor(hrs / 24);
  return `${days}d ago`;
}

function formatTimeBoth(iso) {
  const ist = formatIst(iso);
  const rel = formatRelative(iso);
  return rel ? `${rel} · ${ist}` : ist;
}

function formatSegment(seg) {
  if (!seg || typeof seg !== "object") return "Unknown segment";
  const methodRaw = String(seg.method || "payment").toLowerCase();
  const method =
    methodRaw === "upi"
      ? "UPI"
      : methodRaw === "netbanking"
      ? "Netbanking"
      : methodRaw.toUpperCase();
  const sub = seg.vpa_handle || seg.bank || seg.issuer;
  return sub ? `${method} · ${sub}` : method;
}

function shortOrderId(id) {
  if (!id || id.length <= 14) return id || "—";
  return `${id.slice(0, 8)}…${id.slice(-4)}`;
}

function formatInrFromPaise(paise) {
  if (paise == null) return "—";
  return `₹${(Number(paise) / 100).toLocaleString("en-IN", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  })}`;
}

function formatInr(val) {
  return `₹${Number(val || 0).toLocaleString("en-IN", {
    minimumFractionDigits: 0,
    maximumFractionDigits: 2,
  })}`;
}

function evidenceLabel(evId) {
  if (evId.endsWith("_stats")) return "Segment failure rate vs. baseline";
  if (evId.endsWith("_errors")) return "Error codes & failure sources breakdown";
  if (evId.endsWith("_downtimes")) return "Provider downtime signal log";
  if (evId.endsWith("_changes")) return "Recent merchant configuration changes";
  if (evId.endsWith("_samples")) return "Sampled failed payment attempts";
  if (evId.endsWith("_orders")) return "Affected orders snapshot";
  return evId;
}

function StatusBadge({ status, orderStatus }) {
  if (orderStatus === "paid" || status === "paid" || status === "resolved" || status === "completed") {
    return (
      <span className="badge badge-paid">
        <CheckCircle2 size={14} strokeWidth={1.75} aria-hidden="true" />
        {orderStatus === "paid" ? "Paid" : status === "resolved" ? "Resolved" : "Paid"}
      </span>
    );
  }
  if (status === "sent") {
    return (
      <span className="badge badge-paid">
        <Send size={14} strokeWidth={1.75} aria-hidden="true" />
        Sent
      </span>
    );
  }
  if (status === "held") {
    return (
      <span className="badge badge-held">
        <Clock size={14} strokeWidth={1.75} aria-hidden="true" />
        Held
      </span>
    );
  }
  if (status === "pending_approval" || status === "pending") {
    return (
      <span className="badge badge-warn">
        <AlertCircle size={14} strokeWidth={1.75} aria-hidden="true" />
        Needs approval
      </span>
    );
  }
  if (status === "open") {
    return (
      <span className="badge badge-danger">
        <TriangleAlert size={14} strokeWidth={1.75} aria-hidden="true" />
        Open
      </span>
    );
  }
  if (status === "blocked" || status === "rejected" || status === "failed") {
    return (
      <span className="badge badge-danger">
        <Ban size={14} strokeWidth={1.75} aria-hidden="true" />
        {status === "rejected" ? "Rejected" : status === "failed" ? "Failed" : "Blocked"}
      </span>
    );
  }
  return (
    <span className="badge badge-neutral">
      <Clock size={14} strokeWidth={1.75} aria-hidden="true" />
      {status}
    </span>
  );
}

function StoryIcon({ label }) {
  if (label === "Paid") {
    return (
      <span className="story-icon-circle badge-paid">
        <CheckCircle2 size={16} strokeWidth={1.75} aria-hidden="true" />
      </span>
    );
  }
  if (label === "Failed" || label === "Stopped" || label === "Late Failure Blocked") {
    return (
      <span className="story-icon-circle badge-danger">
        <XCircle size={16} strokeWidth={1.75} aria-hidden="true" />
      </span>
    );
  }
  if (label === "Incident" || label === "Needs Review") {
    return (
      <span className="story-icon-circle badge-warn">
        <TriangleAlert size={16} strokeWidth={1.75} aria-hidden="true" />
      </span>
    );
  }
  if (label === "Sent") {
    return (
      <span className="story-icon-circle badge-paid">
        <Send size={16} strokeWidth={1.75} aria-hidden="true" />
      </span>
    );
  }
  return (
    <span className="story-icon-circle badge-held">
      <Clock size={16} strokeWidth={1.75} aria-hidden="true" />
    </span>
  );
}

export default function App() {
  const [tab, setTab] = useState("overview");
  const [adminKey, setAdminKey] = useState(() => sessionStorage.getItem("pr_admin_key") || "");
  const [simKey, setSimKey] = useState(() => sessionStorage.getItem("pr_sim_key") || "");
  const [draftAdminKey, setDraftAdminKey] = useState(adminKey);
  const [draftSimKey, setDraftSimKey] = useState(simKey);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [metrics, setMetrics] = useState(null);
  const [incidents, setIncidents] = useState([]);
  const [selectedIncident, setSelectedIncident] = useState(null);
  const [selectedOrderTimeline, setSelectedOrderTimeline] = useState(null);
  const [orderLookupId, setOrderLookupId] = useState("");
  const [actions, setActions] = useState([]);
  const [auditLogs, setAuditLogs] = useState([]);

  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [authNeeded, setAuthNeeded] = useState(() => !sessionStorage.getItem("pr_admin_key"));
  const [error, setError] = useState("");
  const [confirmPauseOpen, setConfirmPauseOpen] = useState(false);

  // Incident detail orders table filter + pagination
  const [orderFilter, setOrderFilter] = useState("unpaid"); // unpaid | all
  const [orderPage, setOrderPage] = useState(1);

  // Recovery queue status filter
  const [queueFilter, setQueueFilter] = useState("all");

  async function apiFetch(path, options = {}, overrideKeys = null) {
    const aKey = overrideKeys ? overrideKeys.adminKey : adminKey;
    const sKey = overrideKeys ? overrideKeys.simKey : simKey;
    const headers = {
      "Content-Type": "application/json",
      "X-Admin-Key": aKey,
      "X-Simulator-Key": sKey,
      ...(options.headers || {}),
    };
    const resp = await fetch(`${API_BASE}${path}`, { ...options, headers });
    if (resp.status === 401) {
      const err = new Error("UNAUTHORIZED");
      err.isAuth = true;
      throw err;
    }
    if (!resp.ok) {
      const txt = await resp.text();
      throw new Error(`HTTP ${resp.status}: ${txt}`);
    }
    return resp.json();
  }

  async function loadAll(overrideKeys = null) {
    const activeAdmin = overrideKeys ? overrideKeys.adminKey : adminKey;
    if (!activeAdmin) {
      setAuthNeeded(true);
      setLoading(false);
      return;
    }
    setLoading(true);
    setError("");
    try {
      const [m, incs, acts, logs] = await Promise.all([
        apiFetch("/api/metrics", {}, overrideKeys),
        apiFetch("/api/incidents", {}, overrideKeys),
        apiFetch("/api/recovery-actions", {}, overrideKeys),
        apiFetch("/api/audit-log", {}, overrideKeys),
      ]);
      setAuthNeeded(false);
      setMetrics(m);
      setIncidents(incs);
      setActions(acts);
      setAuditLogs(logs);

      if (incs.length > 0 && !selectedIncident) {
        const detail = await apiFetch(`/api/incidents/${incs[0].id}`, {}, overrideKeys);
        setSelectedIncident(detail);
      }
      if (!selectedOrderTimeline && acts.length > 0) {
        const latestOrderId = acts[0].order_id;
        const tl = await apiFetch(`/api/orders/${latestOrderId}/timeline`, {}, overrideKeys);
        setSelectedOrderTimeline(tl);
        setOrderLookupId(latestOrderId);
      }
    } catch (e) {
      if (e.isAuth) {
        setAuthNeeded(true);
      } else {
        setError(e.message);
      }
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    loadAll();
  }, []);

  async function openOrderStory(orderId) {
    if (!orderId) return;
    setError("");
    setBusy(true);
    try {
      const tl = await apiFetch(`/api/orders/${orderId}/timeline`);
      setSelectedOrderTimeline(tl);
      setOrderLookupId(orderId);
      setTab("story");
    } catch (e) {
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function openIncidentDetail(id) {
    setError("");
    setBusy(true);
    try {
      const detail = await apiFetch(`/api/incidents/${id}`);
      setSelectedIncident(detail);
      setOrderFilter("unpaid");
      setOrderPage(1);
      setTab("detail");
    } catch (e) {
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
    } finally {
      setBusy(false);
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
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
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
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleConfirmKillSwitch() {
    if (!metrics?.live) return;
    setBusy(true);
    setError("");
    setConfirmPauseOpen(false);
    try {
      await apiFetch("/api/recovery/kill-switch", {
        method: "POST",
        body: JSON.stringify({ enabled: !metrics.live.kill_switch_enabled }),
      });
      await loadAll();
    } catch (e) {
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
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
      if (e.isAuth) setAuthNeeded(true);
      else setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  function saveKeys(e) {
    e.preventDefault();
    const nextAdmin = draftAdminKey.trim();
    const nextSim = draftSimKey.trim();
    setAdminKey(nextAdmin);
    setSimKey(nextSim);
    sessionStorage.setItem("pr_admin_key", nextAdmin);
    sessionStorage.setItem("pr_sim_key", nextSim);
    setSettingsOpen(false);
    loadAll({ adminKey: nextAdmin, simKey: nextSim });
  }

  const live = metrics?.live;
  const evalPolicies = metrics?.evaluation?.policies;

  const chartData = useMemo(() => {
    if (!evalPolicies) return [];
    const order = [
      "D_hold_until_resolution",
      "D_offer_alt",
      "D_no_downtime",
      "C",
      "B",
      "A",
    ];
    return order
      .filter((k) => Boolean(evalPolicies[k]))
      .map((k) => ({
        key: k,
        label: POLICY_LABELS[k] || k,
        recoveredInr: Number((evalPolicies[k]?.recovered_inr_per_eligible?.mean || 0).toFixed(2)),
        wastedNudges: Number((evalPolicies[k]?.wasted_nudges?.mean || 0).toFixed(1)),
        isDefault: k === "D_hold_until_resolution",
      }));
  }, [evalPolicies]);

  const openIncidents = useMemo(
    () => incidents.filter((inc) => inc.status === "open"),
    [incidents]
  );

  const primaryOpenIncident = openIncidents[0] || null;
  const primaryHeldCount = useMemo(() => {
    if (!primaryOpenIncident) return 0;
    return actions.filter(
      (a) => a.status === "held" && a.incident_id === primaryOpenIncident.id
    ).length;
  }, [actions, primaryOpenIncident]);

  const hasDemoSeededData = useMemo(
    () =>
      incidents.some((inc) => String(inc.id || "").startsWith("inc_demo")) ||
      actions.some((a) => String(a.order_id || "").startsWith("ord_") && !String(a.incident_id || "").startsWith("inc_rzp")),
    [incidents, actions]
  );

  const filteredQueueActions = useMemo(() => {
    if (queueFilter === "all") return actions;
    if (queueFilter === "paid") return actions.filter((a) => a.order_status === "paid");
    if (queueFilter === "blocked") {
      return actions.filter((a) => a.status === "blocked" || a.status === "rejected");
    }
    return actions.filter((a) => a.status === queueFilter && a.order_status !== "paid");
  }, [actions, queueFilter]);

  const queueCounts = useMemo(
    () => ({
      all: actions.length,
      pending_approval: actions.filter((a) => a.status === "pending_approval" && a.order_status !== "paid").length,
      held: actions.filter((a) => a.status === "held" && a.order_status !== "paid").length,
      sent: actions.filter((a) => a.status === "sent" && a.order_status !== "paid").length,
      paid: actions.filter((a) => a.order_status === "paid").length,
      blocked: actions.filter((a) => a.status === "blocked" || a.status === "rejected").length,
    }),
    [actions]
  );

  const incidentOrdersFiltered = useMemo(() => {
    const allOrders = selectedIncident?.affected_orders || [];
    if (orderFilter === "all") return allOrders;
    return allOrders.filter((o) => o.status !== "paid");
  }, [selectedIncident, orderFilter]);

  const PAGE_SIZE = 20;
  const totalOrderPages = Math.max(1, Math.ceil(incidentOrdersFiltered.length / PAGE_SIZE));
  const safeOrderPage = Math.min(orderPage, totalOrderPages);
  const pagedIncidentOrders = useMemo(() => {
    const start = (safeOrderPage - 1) * PAGE_SIZE;
    return incidentOrdersFiltered.slice(start, start + PAGE_SIZE);
  }, [incidentOrdersFiltered, safeOrderPage]);

  const orderedStorySteps = useMemo(() => {
    const steps = selectedOrderTimeline?.story || [];
    return [...steps].sort((a, b) => new Date(a.timestamp) - new Date(b.timestamp));
  }, [selectedOrderTimeline]);

  const activeNavId = tab === "detail" ? "incidents" : tab;

  function renderNavItems() {
    return NAV_ITEMS.map((item) => {
      const Icon = item.icon;
      const isActive = activeNavId === item.id;
      return (
        <button
          key={item.id}
          type="button"
          className={`nav-item ${isActive ? "active" : ""}`}
          aria-current={isActive ? "page" : undefined}
          onClick={() => {
            setTab(item.id);
            if (item.id === "story" && !selectedOrderTimeline && actions.length > 0) {
              openOrderStory(actions[0].order_id);
            }
          }}
        >
          <Icon size={17} strokeWidth={1.75} aria-hidden="true" />
          <span>{item.label}</span>
        </button>
      );
    });
  }

  return (
    <div className="app-shell">
      <aside className="sidebar" aria-label="Primary navigation">
        <div className="brand">
          <h1 className="brand-name">PulseRecover</h1>
          <p className="brand-sub">UPI payment recovery</p>
        </div>
        <nav className="nav-list">{renderNavItems()}</nav>
      </aside>

      <div className="main-col">
        <header className="topbar">
          <div className="topbar-left">
            <span className="testmode-chip">
              <AlertCircle size={14} strokeWidth={1.75} aria-hidden="true" />
              Test Mode
            </span>
          </div>

          <div className="topbar-actions">
            <button
              type="button"
              className="btn"
              onClick={() => loadAll()}
              disabled={busy || loading}
            >
              <RefreshCw size={16} strokeWidth={1.75} aria-hidden="true" />
              Refresh
            </button>

            <button
              type="button"
              className="btn btn-primary"
              onClick={handleSeedDemo}
              disabled={busy || authNeeded}
            >
              <Play size={16} strokeWidth={1.75} aria-hidden="true" />
              Run demo
            </button>

            <button
              type="button"
              className={live?.kill_switch_enabled ? "btn btn-approve" : "btn btn-danger-outline"}
              onClick={() => setConfirmPauseOpen(true)}
              disabled={busy || !live}
            >
              {live?.kill_switch_enabled ? (
                <>
                  <Play size={16} strokeWidth={1.75} aria-hidden="true" />
                  Resume sending
                </>
              ) : (
                <>
                  <Pause size={16} strokeWidth={1.75} aria-hidden="true" />
                  Pause all sending
                </>
              )}
            </button>

            <div className="settings-wrap">
              <button
                type="button"
                className="btn"
                aria-expanded={settingsOpen}
                aria-label="API key settings"
                onClick={() => {
                  setDraftAdminKey(adminKey);
                  setDraftSimKey(simKey);
                  setSettingsOpen((o) => !o);
                }}
              >
                <Settings size={16} strokeWidth={1.75} aria-hidden="true" />
                Settings
              </button>

              {settingsOpen && (
                <form className="popover" onSubmit={saveKeys}>
                  <h4>API Keys</h4>
                  <div className="field">
                    <label htmlFor="admin-key-input">Admin Key (X-Admin-Key)</label>
                    <input
                      id="admin-key-input"
                      className="input"
                      type="password"
                      value={draftAdminKey}
                      onChange={(e) => setDraftAdminKey(e.target.value)}
                      placeholder="Enter admin key"
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="sim-key-input">Simulator Key (X-Simulator-Key)</label>
                    <input
                      id="sim-key-input"
                      className="input"
                      type="password"
                      value={draftSimKey}
                      onChange={(e) => setDraftSimKey(e.target.value)}
                      placeholder="Enter simulator key"
                    />
                  </div>
                  <div className="modal-actions">
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => setSettingsOpen(false)}
                    >
                      Cancel
                    </button>
                    <button type="submit" className="btn btn-primary btn-sm">
                      Save keys
                    </button>
                  </div>
                </form>
              )}
            </div>
          </div>
        </header>

        <nav className="mobile-nav" aria-label="Mobile navigation">
          {renderNavItems()}
        </nav>

        {live?.kill_switch_enabled && (
          <div className="paused-banner" role="alert">
            <div className="paused-banner-left">
              <ShieldAlert size={18} strokeWidth={1.75} aria-hidden="true" />
              <span>All customer recovery sending is paused (Kill Switch active).</span>
            </div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setConfirmPauseOpen(true)}
              disabled={busy}
            >
              Resume sending
            </button>
          </div>
        )}

        <main className="content">
          {error && (
            <div className="alert-error" role="alert">
              <span>{error}</span>
              <button type="button" className="btn btn-sm" onClick={() => setError("")}>
                Dismiss
              </button>
            </div>
          )}

          {authNeeded ? (
            <div className="empty-state">
              <KeyRound size={28} strokeWidth={1.75} color="#2451E6" aria-hidden="true" />
              <h3>Enter keys to load data</h3>
              <p>
                Open Settings in the top bar and enter your Admin Key and Simulator Key to view live
                incidents, recovery actions, and order timelines.
              </p>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => {
                  setDraftAdminKey(adminKey);
                  setDraftSimKey(simKey);
                  setSettingsOpen(true);
                }}
              >
                <Settings size={16} strokeWidth={1.75} aria-hidden="true" />
                Open Settings
              </button>
            </div>
          ) : loading && !metrics ? (
            <div className="empty-state">
              <RefreshCw size={24} strokeWidth={1.75} color="#475569" aria-hidden="true" />
              <h3>Loading dashboard…</h3>
              <p>Fetching live metrics, incidents, and recovery queue.</p>
            </div>
          ) : (
            <>
              {/* OVERVIEW */}
              {tab === "overview" && (
                <>
                  <div className="page-header">
                    <div>
                      <h2 className="page-title">Overview</h2>
                      <p className="page-subtitle">
                        Incident-aware payment recovery status and 30-seed simulation summary.
                      </p>
                    </div>
                    {hasDemoSeededData && (
                      <span className="badge badge-neutral">
                        <Sparkles size={14} strokeWidth={1.75} aria-hidden="true" />
                        Demo data: simulated
                      </span>
                    )}
                  </div>

                  {primaryOpenIncident && (
                    <div className="incident-banner">
                      <div className="incident-banner-main">
                        <div className="incident-banner-title">
                          <TriangleAlert size={18} strokeWidth={1.75} color="#991B1B" aria-hidden="true" />
                          <span>
                            Open incident: {formatSegment(primaryOpenIncident.segment)}
                          </span>
                          <StatusBadge status="open" />
                        </div>
                        <div className="incident-banner-meta tabular">
                          Started {formatTimeBoth(primaryOpenIncident.started_at)} &middot;{" "}
                          {primaryHeldCount} {primaryHeldCount === 1 ? "order" : "orders"} held
                          {openIncidents.length > 1
                            ? ` · +${openIncidents.length - 1} other open`
                            : ""}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => openIncidentDetail(primaryOpenIncident.id)}
                      >
                        View incident
                      </button>
                    </div>
                  )}

                  <section className="metrics-primary" aria-label="Primary metrics">
                    <div className="metric-card">
                      <div className="metric-label">At risk</div>
                      <div className="metric-value">
                        {live ? formatInr(live.at_risk_gmv_inr) : "—"}
                      </div>
                      <div className="metric-sub tabular">
                        {live ? `${live.affected_orders} affected orders` : ""}
                      </div>
                    </div>

                    <div className="metric-card">
                      <div className="metric-label">Recovered</div>
                      <div className="metric-value">
                        {live ? formatInr(live.recovered_gmv_inr) : "—"}
                      </div>
                      <div className="metric-sub tabular">
                        {live ? `${live.recovered_orders} orders closed` : ""}
                      </div>
                    </div>

                    <div className="metric-card">
                      <div className="metric-label">Open incidents</div>
                      <div className="metric-value">{live?.open_incidents ?? "—"}</div>
                      <div className="metric-sub tabular">
                        {live ? `${live.resolved_incidents} resolved` : ""}
                      </div>
                    </div>

                    <div className="metric-card">
                      <div className="metric-label">Pending approvals</div>
                      <div className="metric-value">{live?.pending_approvals ?? "—"}</div>
                      <div className="metric-sub">High-value or unclear</div>
                    </div>
                  </section>

                  <section className="metrics-secondary" aria-label="Traffic metrics">
                    <div className="metric-mini">
                      <span className="metric-mini-label">Attempts</span>
                      <span className="metric-mini-val">{live?.total_attempts ?? "—"}</span>
                    </div>
                    <div className="metric-mini">
                      <span className="metric-mini-label">Failure rate</span>
                      <span className="metric-mini-val">
                        {live ? `${(live.failure_rate * 100).toFixed(1)}%` : "—"}
                      </span>
                    </div>
                    <div className="metric-mini">
                      <span className="metric-mini-label">Messages sent</span>
                      <span className="metric-mini-val">{live?.messages_sent ?? "—"}</span>
                    </div>
                  </section>

                  {chartData.length > 0 && (
                    <section className="charts-grid" aria-label="Simulation comparison">
                      <div className="card">
                        <h3 className="card-title">Simulation, 30 seeds</h3>
                        <p className="chart-sub">
                          Recovered ₹ per eligible order (live default highlighted)
                        </p>
                        <ResponsiveContainer width="100%" height={260}>
                          <BarChart
                            layout="vertical"
                            data={chartData}
                            margin={{ top: 4, right: 64, left: 4, bottom: 4 }}
                          >
                            <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" horizontal={false} />
                            <XAxis
                              type="number"
                              stroke="#475569"
                              tick={{ fontSize: 12 }}
                              domain={[0, 1000]}
                            />
                            <YAxis
                              type="category"
                              dataKey="label"
                              width={175}
                              stroke="#475569"
                              tick={{ fontSize: 12, fill: "#0F172A" }}
                            />
                            <Tooltip formatter={(v) => [`₹${v}`, "Recovered / eligible"]} />
                            <Bar dataKey="recoveredInr" radius={[0, 4, 4, 0]} barSize={22}>
                              {chartData.map((entry) => (
                                <Cell
                                  key={entry.key}
                                  fill={entry.isDefault ? "#2451E6" : "#CBD5E1"}
                                />
                              ))}
                              <LabelList
                                dataKey="recoveredInr"
                                position="right"
                                formatter={(v) => `₹${v}`}
                                style={{ fontSize: 12, fill: "#0F172A", fontWeight: 600 }}
                              />
                            </Bar>
                          </BarChart>
                        </ResponsiveContainer>
                      </div>

                      <div className="card">
                        <h3 className="card-title">Simulation, 30 seeds</h3>
                        <p className="chart-sub">
                          Wasted nudges per run during outages (lower is better)
                        </p>
                        <ResponsiveContainer width="100%" height={260}>
                          <BarChart
                            layout="vertical"
                            data={chartData}
                            margin={{ top: 4, right: 56, left: 4, bottom: 4 }}
                          >
                            <CartesianGrid strokeDasharray="3 3" stroke="#E5E7EB" horizontal={false} />
                            <XAxis type="number" stroke="#475569" tick={{ fontSize: 12 }} />
                            <YAxis
                              type="category"
                              dataKey="label"
                              width={175}
                              stroke="#475569"
                              tick={{ fontSize: 12, fill: "#0F172A" }}
                            />
                            <Tooltip formatter={(v) => [v, "Wasted nudges / run"]} />
                            <Bar dataKey="wastedNudges" radius={[0, 4, 4, 0]} barSize={22}>
                              {chartData.map((entry) => (
                                <Cell
                                  key={entry.key}
                                  fill={entry.isDefault ? "#2451E6" : "#CBD5E1"}
                                />
                              ))}
                              <LabelList
                                dataKey="wastedNudges"
                                position="right"
                                style={{ fontSize: 12, fill: "#0F172A", fontWeight: 600 }}
                              />
                            </Bar>
                          </BarChart>
                        </ResponsiveContainer>
                      </div>
                    </section>
                  )}
                </>
              )}

              {/* INCIDENTS LIST */}
              {tab === "incidents" && (
                <>
                  <div className="page-header">
                    <div>
                      <h2 className="page-title">Incidents</h2>
                      <p className="page-subtitle">
                        Detected route outages and anomalies across payment segments.
                      </p>
                    </div>
                  </div>

                  <div className="card">
                    {incidents.length === 0 ? (
                      <div className="empty-state" style={{ border: "none", padding: 16 }}>
                        <TriangleAlert size={24} strokeWidth={1.75} color="#475569" aria-hidden="true" />
                        <h3>No incidents recorded</h3>
                        <p>Click “Run demo” in the top bar to simulate an outage and inspect it.</p>
                      </div>
                    ) : (
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Segment</th>
                              <th>Status</th>
                              <th>Signals</th>
                              <th>Started (IST)</th>
                              <th>Actions</th>
                            </tr>
                          </thead>
                          <tbody>
                            {incidents.map((inc) => (
                              <tr key={inc.id}>
                                <td data-label="Segment">
                                  <strong>{formatSegment(inc.segment)}</strong>
                                </td>
                                <td data-label="Status">
                                  <StatusBadge status={inc.status} />
                                </td>
                                <td data-label="Signals">
                                  {(inc.evidence?.signal_types || []).length > 0 ? (
                                    (inc.evidence?.signal_types || []).map((sig) => (
                                      <span
                                        key={sig}
                                        className="badge badge-held"
                                        style={{ marginRight: 6 }}
                                      >
                                        <Clock size={12} strokeWidth={1.75} aria-hidden="true" />
                                        {sig.replace(/_/g, " ")}
                                      </span>
                                    ))
                                  ) : (
                                    <span className="badge badge-neutral">Statistical</span>
                                  )}
                                </td>
                                <td data-label="Started" className="tabular">
                                  {formatTimeBoth(inc.started_at)}
                                </td>
                                <td data-label="Actions">
                                  <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                                    <button
                                      type="button"
                                      className="btn btn-sm"
                                      onClick={() => openIncidentDetail(inc.id)}
                                    >
                                      Detail
                                    </button>
                                    <button
                                      type="button"
                                      className="btn btn-primary btn-sm"
                                      onClick={() => runInvestigation(inc.id)}
                                      disabled={busy}
                                    >
                                      Investigate
                                    </button>
                                  </div>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* INCIDENT DETAIL */}
              {tab === "detail" && selectedIncident && (
                <>
                  <div className="page-header">
                    <div>
                      <button
                        type="button"
                        className="link-btn"
                        style={{ display: "inline-flex", alignItems: "center", gap: 4, marginBottom: 8 }}
                        onClick={() => setTab("incidents")}
                      >
                        <ArrowLeft size={15} strokeWidth={1.75} aria-hidden="true" />
                        Back to Incidents
                      </button>
                      <h2 className="page-title">
                        {formatSegment(selectedIncident.incident.segment)}
                      </h2>
                      <p className="page-subtitle tabular">
                        Started {formatTimeBoth(selectedIncident.incident.started_at)}
                        {selectedIncident.incident.resolved_at
                          ? ` · Resolved ${formatTimeBoth(selectedIncident.incident.resolved_at)}`
                          : ""}
                      </p>
                    </div>
                    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                      <StatusBadge status={selectedIncident.incident.status} />
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => runInvestigation(selectedIncident.incident.id)}
                        disabled={busy}
                      >
                        {selectedIncident.incident.evidence?.investigation
                          ? "Re-investigate"
                          : "Investigate"}
                      </button>
                    </div>
                  </div>

                  {/* Diagnosis Card */}
                  <div className="card">
                    <h3 className="card-title">Diagnosis & Evidence</h3>
                    {selectedIncident.incident.evidence?.investigation ? (() => {
                      const inv = selectedIncident.incident.evidence.investigation;
                      const out = inv.output || {};
                      const isLlm = inv.classifier_mode === "llm";
                      const stats = selectedIncident.incident.evidence?.stats;
                      return (
                        <>
                          <div className="kv-block">
                            <div className="kv-label">Cause</div>
                            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                              <strong style={{ fontSize: 18 }}>
                                {CAUSE_LABELS[out.cause] || out.cause}
                              </strong>
                              {isLlm ? (
                                <span className="badge badge-ai">
                                  <Sparkles size={14} strokeWidth={1.75} aria-hidden="true" />
                                  AI · {inv.model_version}
                                </span>
                              ) : (
                                <span className="badge badge-neutral">
                                  <Cpu size={14} strokeWidth={1.75} aria-hidden="true" />
                                  {inv.classifier_mode === "rules_fallback"
                                    ? "Rules fallback (deterministic)"
                                    : "Rules engine (deterministic)"}
                                </span>
                              )}
                            </div>
                          </div>

                          <div className="split-2">
                            <div className="kv-block">
                              <div className="kv-label">Evidence in plain words</div>
                              <ul className="plain-list">
                                {stats && (
                                  <li className="tabular">
                                    Observed {stats.failures ?? stats.k_win} failed attempts out of{" "}
                                    {stats.attempts ?? stats.n_win} (
                                    {(((stats.failure_rate ?? 0) * 100)).toFixed(1)}% vs.{" "}
                                    {(((stats.baseline_rate ?? 0) * 100)).toFixed(1)}% baseline).
                                  </li>
                                )}
                                {(out.supporting_evidence_ids || []).map((evId) => (
                                  <li key={evId}>{evidenceLabel(evId)}</li>
                                ))}
                                {(out.contradictory_evidence_ids || []).length > 0 && (
                                  <li>
                                    Contradictory signals checked:{" "}
                                    {out.contradictory_evidence_ids.map(evidenceLabel).join(", ")}
                                  </li>
                                )}
                              </ul>
                            </div>

                            <div className="kv-block">
                              <div className="kv-label">What is unknown</div>
                              {(out.unknowns || []).length > 0 ? (
                                <ul className="plain-list">
                                  {out.unknowns.map((u) => (
                                    <li key={u}>{u.replace(/_/g, " ")}</li>
                                  ))}
                                </ul>
                              ) : (
                                <p style={{ margin: "6px 0 0", color: "var(--text-secondary)" }}>
                                  No unresolved unknowns flagged.
                                </p>
                              )}
                            </div>
                          </div>

                          <details className="details-box">
                            <summary>Details (IDs & raw JSON)</summary>
                            <div style={{ marginTop: 8, fontSize: 13, color: "var(--text-secondary)" }}>
                              Incident ID: <code>{selectedIncident.incident.id}</code> &middot;{" "}
                              {inv.tool_calls_used} tool calls &middot; {Math.round(inv.latency_ms)} ms
                              {inv.fallback_reason ? ` · Fallback: ${inv.fallback_reason}` : ""}
                            </div>
                            <pre>{JSON.stringify(inv, null, 2)}</pre>
                          </details>
                        </>
                      );
                    })() : (
                      <p style={{ margin: 0, color: "var(--text-secondary)" }}>
                        Not investigated yet. Click “Investigate” above to run the read-only investigator.
                      </p>
                    )}
                  </div>

                  {/* Affected Orders Card */}
                  <div className="card">
                    <div className="page-header" style={{ marginBottom: 12 }}>
                      <h3 className="card-title" style={{ margin: 0 }}>
                        Affected Orders
                      </h3>
                      <div className="chip-row" style={{ marginBottom: 0 }}>
                        <button
                          type="button"
                          className={`chip ${orderFilter === "unpaid" ? "active" : ""}`}
                          onClick={() => {
                            setOrderFilter("unpaid");
                            setOrderPage(1);
                          }}
                        >
                          Unpaid
                        </button>
                        <button
                          type="button"
                          className={`chip ${orderFilter === "all" ? "active" : ""}`}
                          onClick={() => {
                            setOrderFilter("all");
                            setOrderPage(1);
                          }}
                        >
                          All
                        </button>
                      </div>
                    </div>

                    {pagedIncidentOrders.length === 0 ? (
                      <p style={{ margin: 0, color: "var(--text-secondary)" }}>
                        No {orderFilter === "unpaid" ? "unpaid " : ""}orders matched this segment.
                      </p>
                    ) : (
                      <>
                        <div className="table-wrap">
                          <table className="data-table">
                            <thead>
                              <tr>
                                <th>Order</th>
                                <th>Amount</th>
                                <th>Status</th>
                                <th>Recovery</th>
                              </tr>
                            </thead>
                            <tbody>
                              {pagedIncidentOrders.map((o) => (
                                <tr key={o.id}>
                                  <td data-label="Order">
                                    <button
                                      type="button"
                                      className="link-btn mono"
                                      onClick={() => openOrderStory(o.id)}
                                      title={o.id}
                                    >
                                      {shortOrderId(o.id)}
                                    </button>
                                  </td>
                                  <td data-label="Amount" className="tabular">
                                    {formatInrFromPaise(o.amount)}
                                  </td>
                                  <td data-label="Status">
                                    <StatusBadge status={o.status} />
                                  </td>
                                  <td data-label="Recovery">{o.recovery_status}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>

                        <div className="pagination">
                          <span className="pagination-info">
                            Showing {(safeOrderPage - 1) * PAGE_SIZE + 1}–
                            {(safeOrderPage - 1) * PAGE_SIZE + pagedIncidentOrders.length} of{" "}
                            {incidentOrdersFiltered.length}{" "}
                            {orderFilter === "unpaid" ? "unpaid " : ""}
                            {incidentOrdersFiltered.length === 1 ? "order" : "orders"}
                          </span>
                          <div style={{ display: "flex", gap: 8 }}>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={safeOrderPage <= 1}
                              onClick={() => setOrderPage((p) => Math.max(1, p - 1))}
                            >
                              <ChevronLeft size={15} strokeWidth={1.75} aria-hidden="true" />
                              Prev
                            </button>
                            <button
                              type="button"
                              className="btn btn-sm"
                              disabled={safeOrderPage >= totalOrderPages}
                              onClick={() => setOrderPage((p) => Math.min(totalOrderPages, p + 1))}
                            >
                              Next
                              <ChevronRight size={15} strokeWidth={1.75} aria-hidden="true" />
                            </button>
                          </div>
                        </div>
                      </>
                    )}
                  </div>
                </>
              )}

              {/* RECOVERY QUEUE */}
              {tab === "queue" && (
                <>
                  <div className="page-header">
                    <div>
                      <h2 className="page-title">Recovery Queue</h2>
                      <p className="page-subtitle">
                        Held, sent, paid, and approval-pending recovery actions.
                      </p>
                    </div>
                  </div>

                  <div className="card">
                    <div className="chip-row" role="group" aria-label="Filter by action status">
                      {[
                        { id: "all", label: "All" },
                        { id: "pending_approval", label: "Needs approval" },
                        { id: "held", label: "Held" },
                        { id: "sent", label: "Sent" },
                        { id: "paid", label: "Paid" },
                        { id: "blocked", label: "Blocked" },
                      ].map((f) => (
                        <button
                          key={f.id}
                          type="button"
                          className={`chip ${queueFilter === f.id ? "active" : ""}`}
                          onClick={() => setQueueFilter(f.id)}
                        >
                          <span>{f.label}</span>
                          <span className="tabular">({queueCounts[f.id]})</span>
                        </button>
                      ))}
                    </div>

                    {filteredQueueActions.length === 0 ? (
                      <div className="empty-state" style={{ border: "none", padding: 16 }}>
                        <ListChecks size={24} strokeWidth={1.75} color="#475569" aria-hidden="true" />
                        <h3>No matching actions</h3>
                        <p>No recovery actions match the selected filter.</p>
                      </div>
                    ) : (
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Amount &amp; Reason</th>
                              <th>Order</th>
                              <th>Status</th>
                              <th>Link</th>
                              <th style={{ textAlign: "right" }}>Action</th>
                            </tr>
                          </thead>
                          <tbody>
                            {filteredQueueActions.map((a) => (
                              <tr key={a.id}>
                                <td data-label="Amount & Reason">
                                  <div style={{ fontWeight: 700 }} className="tabular">
                                    {formatInrFromPaise(a.order_amount)}
                                  </div>
                                  <div style={{ color: "var(--text)", marginTop: 2 }}>
                                    {a.plain_why || a.decision_reason}
                                    {a.order_status === "paid" ? " Order is now paid." : ""}
                                  </div>
                                  <details className="details-box">
                                    <summary>Details</summary>
                                    <pre>
                                      {JSON.stringify(
                                        {
                                          action_id: a.id,
                                          order_id: a.order_id,
                                          step: a.step,
                                          decision_reason: a.decision_reason,
                                          next_check_ist: a.next_check_at
                                            ? formatIst(a.next_check_at)
                                            : null,
                                        },
                                        null,
                                        2
                                      )}
                                    </pre>
                                  </details>
                                </td>
                                <td data-label="Order">
                                  <button
                                    type="button"
                                    className="link-btn mono"
                                    onClick={() => openOrderStory(a.order_id)}
                                    title={a.order_id}
                                  >
                                    {shortOrderId(a.order_id)}
                                  </button>
                                  <div style={{ fontSize: 12, color: "var(--text-secondary)" }}>
                                    step {a.step}
                                  </div>
                                </td>
                                <td data-label="Status">
                                  <StatusBadge status={a.status} orderStatus={a.order_status} />
                                </td>
                                <td data-label="Link">
                                  {a.link_url ? (
                                    <a
                                      href={a.link_url}
                                      target="_blank"
                                      rel="noreferrer"
                                      className="link-btn"
                                      style={{ display: "inline-flex", alignItems: "center", gap: 4 }}
                                    >
                                      Open link
                                      <ExternalLink size={13} strokeWidth={1.75} aria-hidden="true" />
                                    </a>
                                  ) : (
                                    "—"
                                  )}
                                </td>
                                <td data-label="Action" style={{ textAlign: "right" }}>
                                  {a.status === "pending_approval" ? (
                                    <div style={{ display: "inline-flex", gap: 8 }}>
                                      <button
                                        type="button"
                                        className="btn btn-approve"
                                        onClick={() => handleActionDecision(a.id, "approve")}
                                        disabled={busy}
                                      >
                                        Approve
                                      </button>
                                      <button
                                        type="button"
                                        className="btn btn-reject"
                                        onClick={() => handleActionDecision(a.id, "reject")}
                                        disabled={busy}
                                      >
                                        Reject
                                      </button>
                                    </div>
                                  ) : (
                                    "—"
                                  )}
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                </>
              )}

              {/* ORDER STORY */}
              {tab === "story" && (
                <>
                  <div className="page-header">
                    <div>
                      <h2 className="page-title">Order Story</h2>
                      <p className="page-subtitle">
                        Chronological lifecycle of a single failed payment and recovery attempt.
                      </p>
                    </div>
                    <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
                      <input
                        className="input mono"
                        style={{ width: 210 }}
                        value={orderLookupId}
                        onChange={(e) => setOrderLookupId(e.target.value)}
                        placeholder="Order ID (ord_...)"
                        aria-label="Order ID"
                      />
                      <button
                        type="button"
                        className="btn btn-primary"
                        onClick={() => openOrderStory(orderLookupId)}
                        disabled={busy || !orderLookupId}
                      >
                        Load story
                      </button>
                    </div>
                  </div>

                  {actions.length > 0 && (
                    <div className="chip-row">
                      {actions.slice(0, 6).map((a) => (
                        <button
                          key={a.id}
                          type="button"
                          className={`chip ${
                            selectedOrderTimeline?.order?.id === a.order_id ? "active" : ""
                          }`}
                          onClick={() => openOrderStory(a.order_id)}
                        >
                          <span className="mono">{shortOrderId(a.order_id)}</span>
                          <span>&middot;</span>
                          <span>{formatInrFromPaise(a.order_amount)}</span>
                        </button>
                      ))}
                    </div>
                  )}

                  {selectedOrderTimeline ? (
                    <div className="card">
                      <div className="page-header" style={{ marginBottom: 12 }}>
                        <div>
                          <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                            <strong style={{ fontSize: 18 }} className="tabular">
                              {formatInrFromPaise(selectedOrderTimeline.order.amount)}
                            </strong>
                            <StatusBadge status={selectedOrderTimeline.order.status} />
                          </div>
                          <div style={{ fontSize: 13, color: "var(--text-secondary)", marginTop: 4 }}>
                            Order <span className="mono">{shortOrderId(selectedOrderTimeline.order.id)}</span>{" "}
                            &middot; Recovery status: {selectedOrderTimeline.order.recovery_status}
                          </div>
                        </div>
                      </div>

                      <div className="story-timeline">
                        {orderedStorySteps.map((step, idx) => (
                          <div className="story-item" key={`${step.label}-${step.timestamp}-${idx}`}>
                            <div className="story-rail">
                              <StoryIcon label={step.label} />
                              {idx < orderedStorySteps.length - 1 && <div className="story-line" />}
                            </div>
                            <div className="story-card">
                              <div className="story-card-head">
                                <div className="story-badges">
                                  <strong>{step.label}</strong>
                                  <span
                                    className={`badge ${
                                      step.origin === "real_test_mode" ? "badge-paid" : "badge-ai"
                                    }`}
                                  >
                                    {step.origin === "real_test_mode" ? (
                                      <>
                                        <CheckCircle2 size={12} strokeWidth={1.75} aria-hidden="true" />
                                        Real (Test Mode)
                                      </>
                                    ) : (
                                      <>
                                        <Sparkles size={12} strokeWidth={1.75} aria-hidden="true" />
                                        Simulated
                                      </>
                                    )}
                                  </span>
                                </div>
                                <span className="story-time">
                                  {formatTimeBoth(step.timestamp)}
                                </span>
                              </div>
                              <div className="story-summary">{step.summary}</div>
                              <details className="details-box">
                                <summary>Details</summary>
                                <pre>{JSON.stringify(step.details, null, 2)}</pre>
                              </details>
                            </div>
                          </div>
                        ))}
                      </div>

                      <details className="details-box" style={{ marginTop: 16 }}>
                        <summary>Details (full order timeline JSON)</summary>
                        <pre>{JSON.stringify(selectedOrderTimeline, null, 2)}</pre>
                      </details>
                    </div>
                  ) : (
                    <div className="empty-state">
                      <Route size={24} strokeWidth={1.75} color="#475569" aria-hidden="true" />
                      <h3>No order selected</h3>
                      <p>Run the demo or select an order from Recovery Queue or Incidents.</p>
                    </div>
                  )}
                </>
              )}

              {/* AUDIT LOG */}
              {tab === "audit" && (
                <>
                  <div className="page-header">
                    <div>
                      <h2 className="page-title">Audit Log</h2>
                      <p className="page-subtitle">
                        Append-only log of state changes, policy decisions, and operator controls.
                      </p>
                    </div>
                  </div>

                  <div className="card">
                    {auditLogs.length === 0 ? (
                      <div className="empty-state" style={{ border: "none", padding: 16 }}>
                        <ScrollText size={24} strokeWidth={1.75} color="#475569" aria-hidden="true" />
                        <h3>No audit entries yet</h3>
                        <p>Events and policy evaluations will appear here as they run.</p>
                      </div>
                    ) : (
                      <div className="table-wrap">
                        <table className="data-table">
                          <thead>
                            <tr>
                              <th>Time (IST)</th>
                              <th>Actor</th>
                              <th>Decision</th>
                              <th>Reason</th>
                              <th>Object</th>
                            </tr>
                          </thead>
                          <tbody>
                            {auditLogs.map((l) => (
                              <tr key={l.id}>
                                <td data-label="Time (IST)" className="tabular">
                                  {formatIst(l.time)}
                                </td>
                                <td data-label="Actor">{l.actor}</td>
                                <td data-label="Decision">
                                  <span className="badge badge-neutral">
                                    {l.decision.replace(/_/g, " ")}
                                  </span>
                                </td>
                                <td data-label="Reason">{l.reason}</td>
                                <td data-label="Object">
                                  <details className="details-box" style={{ marginTop: 0 }}>
                                    <summary>{l.object_type}</summary>
                                    <pre>
                                      {JSON.stringify(
                                        { id: l.id, object_type: l.object_type, object_id: l.object_id },
                                        null,
                                        2
                                      )}
                                    </pre>
                                  </details>
                                </td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                </>
              )}
            </>
          )}
        </main>
      </div>

      {confirmPauseOpen && (
        <div className="modal-backdrop" role="presentation" onClick={() => setConfirmPauseOpen(false)}>
          <div
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="kill-switch-title"
            onClick={(e) => e.stopPropagation()}
          >
            <h3 id="kill-switch-title">
              {live?.kill_switch_enabled ? "Resume all sending?" : "Pause all sending?"}
            </h3>
            <p>
              {live?.kill_switch_enabled
                ? "New eligible recovery messages will be allowed to send again."
                : "All new customer recovery links and messages will be blocked immediately until you resume."}
            </p>
            <div className="modal-actions">
              <button
                type="button"
                className="btn"
                onClick={() => setConfirmPauseOpen(false)}
              >
                Cancel
              </button>
              <button
                type="button"
                className={live?.kill_switch_enabled ? "btn btn-primary" : "btn btn-danger-solid"}
                onClick={handleConfirmKillSwitch}
                disabled={busy}
              >
                {live?.kill_switch_enabled ? "Confirm resume" : "Confirm pause"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
