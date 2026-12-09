// Monitoring Center: service health, resource charts, dependency map and risk forecasts.

import { api } from "../core/api.js";
import { $, h, mount } from "../core/dom.js";
import { dateTime, label, metric, METRIC_LABELS } from "../core/format.js";
import { initPage } from "../core/layout.js";
import { lineChart } from "../components/charts.js";
import { dependencyGraph } from "../components/dependency-graph.js";
import { dataTable } from "../components/table.js";
import { badge, card, errorToast, healthDot, loading } from "../components/ui.js";

const CHARTS = [["cpu_pct", "CPU usage", "%"], ["memory_pct", "Memory usage", "%"], ["disk_pct", "Disk usage", "%"],
  ["latency_p95_ms", "API response time (p95)", " ms"], ["error_rate_pct", "HTTP error rate", "%"], ["request_rate_rps", "Request volume", " rps"],
  ["db_pool_used_pct", "DB connection pool", "%"]];

if (initPage({ title: "Monitoring Center", crumb: "Operations / monitoring" })) {
  const params = new URLSearchParams(window.location.search);
  const state = { service: params.get("service") || "", minutes: 30 };
  const health = h("div", {}, loading(4));
  const deps = h("div", {}, loading(3));
  const risks = h("div", {}, loading(3));
  const canvases = Object.fromEntries(CHARTS.map(([m]) => [m, h("canvas", { "aria-label": m })]));
  const serviceSelect = h("select", { class: "input", onchange: (e) => { state.service = e.target.value; loadCharts(); } },
    h("option", { value: "" }, "All services"),
    ["payment-api", "orders-api", "auth-service", "payment-gateway", "shop-db"].map((s) => h("option", { value: s }, s)));
  serviceSelect.value = state.service;
  const range = h("div", { class: "segmented" }, [15, 30, 60, 180].map((m) =>
    h("button", { class: m === state.minutes ? "active" : "", onclick: (e) => {
      state.minutes = m; [...range.children].forEach((b) => b.classList.remove("active")); e.target.classList.add("active"); loadCharts();
    } }, m < 60 ? `${m}m` : `${m / 60}h`)));

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Monitoring Center"),
      h("div", { class: "lead", id: "mon-lead" }, "Golden signals and resources for every monitored service.")),
      h("span", { class: "spacer" }), serviceSelect, range),
    card("Service health", health),
    h("div", { class: "grid cols-2" }, CHARTS.map(([m, title]) => card(title, h("div", { class: "chart-box" }, canvases[m])))),
    card("Service dependency map", deps),
    card("Predicted risks (estimates, not certainties)", risks));

  async function loadHealth() {
    const data = await api.get("/api/monitoring/services");
    $("#mon-lead").textContent = `Telemetry source: ${data.mode === "live" ? "Prometheus (live ShopStack)" : "synthetic simulator"} · updated ${dateTime(data.time)}`;
    mount(health, dataTable([
      { key: "display_name", label: "Service", render: (r) => h("div", { class: "row" }, healthDot(r.status), h("div", {}, r.display_name, h("div", { class: "subtle" }, r.name))) },
      { key: "status", label: "Health", render: (r) => badge(r.status) },
      { key: "tier", label: "Tier" },
      ...["error_rate_pct", "latency_p95_ms", "request_rate_rps", "cpu_pct", "memory_pct", "disk_pct", "db_pool_used_pct"].map((m) => ({
        key: m, label: METRIC_LABELS[m][0], render: (r) => (r.metrics[m] !== undefined ? metric(m, r.metrics[m]) : "-") })),
      { key: "open_incidents", label: "Open incidents", render: (r) => (r.open_incidents ? badge("bad", r.open_incidents) : "0") },
    ], data.services.filter((s) => s.monitored), { onRowClick: (r) => { serviceSelect.value = r.name; state.service = r.name; loadCharts(); } }));
    const graph = await api.get("/api/monitoring/dependencies");
    const status = Object.fromEntries(data.services.map((s) => [s.name, s.status === "unknown" ? "" : s.status]));
    mount(deps, dependencyGraph(graph, status), h("p", { class: "subtle", style: { marginTop: "8px" } },
      "Arrows point from a service to what it depends on. A failure on the right can surface on everything to its left."));
  }

  async function loadCharts() {
    try {
      const data = await api.get("/api/monitoring/metrics", { service: state.service || undefined, minutes: state.minutes });
      for (const [m, , unit] of CHARTS) {
        const series = Object.entries(data.series).filter(([, v]) => v[m]?.length).map(([svc, v]) => ({ name: svc, points: v[m] }));
        lineChart(canvases[m], series, { unit, yMax: unit === "%" ? 100 : undefined });
      }
    } catch (err) { errorToast(err); }
  }

  async function loadRisks() {
    const list = await api.get("/api/monitoring/risks");
    mount(risks, dataTable([
      { key: "service", label: "Service" }, { key: "metric", label: "Metric", render: (r) => label(r.metric) },
      { key: "risk_level", label: "Risk", render: (r) => badge({ critical: "bad", high: "bad", medium: "warn", low: "idle" }[r.risk_level], label(r.risk_level)) },
      { key: "eta", label: "Possible limit reached", render: (r) => (r.eta_low ? `${dateTime(r.eta_low)} – ${dateTime(r.eta_high)}` : "already near limit") },
      { key: "recommendation", label: "Recommendation", render: (r) => h("span", { class: "subtle" }, r.recommendation) },
    ], list, { emptyText: "No resource is trending towards its limit." }));
  }

  const refresh = () => Promise.all([loadHealth(), loadRisks()]).catch(errorToast);
  refresh();
  loadCharts();
  setInterval(refresh, 15000);
  setInterval(loadCharts, 30000);
}
