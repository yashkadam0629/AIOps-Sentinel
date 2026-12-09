// Main dashboard: KPIs, service health, recent incidents, live agent activity, performance charts.

import { api } from "../core/api.js";
import { $, clear, h, mount } from "../core/dom.js";
import { agentLabel, ago, duration, metric, num, pct, time } from "../core/format.js";
import { initPage, onLiveEvent } from "../core/layout.js";
import { lineChart } from "../components/charts.js";
import { dataTable } from "../components/table.js";
import { badge, card, empty, errorToast, healthDot, kpi, loading, severity } from "../components/ui.js";

if (initPage({ title: "Dashboard", crumb: "Operations overview" })) {
  const content = $("#content");
  const kpis = h("div", { class: "grid kpis" }, loading(2));
  const services = h("div", { class: "svc-grid" }, loading(4));
  const recent = h("div", {}, loading(5));
  const feed = h("div", { class: "feed", "aria-live": "polite" }, empty("Waiting for agent activity..."));
  const errCanvas = h("canvas", { "aria-label": "Error rate chart" });
  const latCanvas = h("canvas", { "aria-label": "Latency chart" });

  mount(content,
    h("div", { class: "page-head" },
      h("div", {}, h("h1", {}, "Operations overview"),
        h("div", { class: "lead" }, "Live state of the monitored services and the agents working on them.")),
      h("div", { class: "spacer" }),
      h("a", { class: "btn", href: "/pages/simulation.html" }, "Open Simulation Lab")),
    kpis,
    h("div", { class: "grid main-side" },
      card("Service health", services, [h("a", { class: "btn ghost sm", href: "/pages/monitoring.html" }, "Monitoring")]),
      card("Live agent activity", feed)),
    h("div", { class: "grid cols-2" },
      card("Error rate (last 30 min)", h("div", { class: "chart-box" }, errCanvas)),
      card("p95 latency (last 30 min)", h("div", { class: "chart-box" }, latCanvas))),
    card("Recent incidents", recent, [h("a", { class: "btn ghost sm", href: "/pages/incidents.html" }, "All incidents")]));

  async function loadKpis() {
    const [o, s] = await Promise.all([api.get("/api/analytics/overview"), api.get("/api/monitoring/services")]);
    mount(kpis,
      kpi("Total incidents", num(o.total_incidents, 0), { foot: `${o.escalated_incidents} escalated` }),
      kpi("Active", num(o.active_incidents, 0), { tone: o.active_incidents ? "warn" : "" , foot: "open right now" }),
      kpi("Critical (P1)", num(o.critical_incidents, 0), { tone: o.critical_incidents ? "bad" : "", foot: "open P1 incidents" }),
      kpi("Resolved", num(o.resolved_incidents, 0), { tone: "ok", foot: `${o.resolved_by_remediation} by agent remediation` }),
      kpi("Avg resolution (MTTR)", duration(o.mttr_seconds), { tone: "accent", foot: o.mttd_seconds ? `MTTD ${duration(o.mttd_seconds)}` : "detect time n/a" }),
      kpi("Service availability", `${num(s.availability_pct, 1)}%`, { tone: s.availability_pct < 100 ? "warn" : "ok",
        foot: o.diagnosis_accuracy !== null ? `Diagnosis accuracy ${pct(o.diagnosis_accuracy)}` : `${s.services.filter((x) => x.monitored).length} services monitored` }));
    mount(services, s.services.filter((x) => x.monitored).map((svc) =>
      h("a", { class: "svc", href: `/pages/monitoring.html?service=${encodeURIComponent(svc.name)}`, style: { color: "inherit", textDecoration: "none" } },
        h("div", { class: "svc-name" }, healthDot(svc.status), svc.display_name, h("span", { class: "spacer" }),
          svc.open_incidents ? badge("bad", `${svc.open_incidents} open`) : badge(svc.status)),
        h("div", { class: "svc-metrics" },
          ["error_rate_pct", "latency_p95_ms", "cpu_pct", "memory_pct"].map((m) =>
            h("div", {}, `${{ error_rate_pct: "Errors", latency_p95_ms: "p95", cpu_pct: "CPU", memory_pct: "Mem" }[m]} `,
              h("b", {}, svc.metrics[m] !== undefined ? metric(m, svc.metrics[m]) : "-")))))));
  }

  async function loadRecent() {
    const list = await api.get("/api/incidents", { page_size: 8 });
    mount(recent, dataTable([
      { key: "code", label: "ID", render: (r) => h("span", { class: "mono" }, r.code) },
      { key: "title", label: "Incident" },
      { key: "severity", label: "Sev", render: (r) => severity(r.severity) },
      { key: "status", label: "Status", render: (r) => badge(r.status) },
      { key: "service", label: "Service", class: "hide-sm" },
      { key: "detected_at", label: "Detected", render: (r) => ago(r.detected_at) },
      { key: "resolution_seconds", label: "Resolution", render: (r) => duration(r.resolution_seconds), class: "hide-sm" },
    ], list.items, { onRowClick: (r) => { window.location.href = `/pages/investigation.html?id=${r.id}`; },
      emptyText: "No incidents yet. Trigger one from the Simulation Lab." }));
  }

  async function loadCharts() {
    const [err, lat] = await Promise.all([
      api.get("/api/monitoring/metrics", { metric: "error_rate_pct", minutes: 30 }),
      api.get("/api/monitoring/metrics", { metric: "latency_p95_ms", minutes: 30 }),
    ]);
    const series = (data, m) => Object.entries(data.series).map(([svc, metrics]) => ({ name: svc, points: metrics[m] }));
    lineChart(errCanvas, series(err, "error_rate_pct"), { unit: "%", thresholds: [{ label: "P2 threshold", value: 10 }] });
    lineChart(latCanvas, series(lat, "latency_p95_ms"), { unit: " ms" });
  }

  function addFeed(event) {
    if (feed.querySelector(".empty")) clear(feed);
    const item = h("div", { class: "feed-item new" },
      h("div", { class: "feed-time" }, time(event.ts)),
      h("div", {}, h("span", { class: "feed-agent" }, event.agent ? agentLabel(event.agent) : "System"),
        event.summary || event.event_type,
        event.incident_id ? h("a", { href: `/pages/investigation.html?id=${event.incident_id}`, style: { marginLeft: "6px" } }, "view") : null));
    feed.prepend(item);
    while (feed.children.length > 60) feed.lastChild.remove();
  }

  const refresh = () => Promise.all([loadKpis(), loadRecent()]).catch(errorToast);
  refresh();
  loadCharts().catch(errorToast);
  setInterval(refresh, 15000);
  setInterval(() => loadCharts().catch(() => {}), 30000);
  let pending = null;
  onLiveEvent((event) => {
    if (event.event_type === "notification") return;
    addFeed(event);
    clearTimeout(pending);
    pending = setTimeout(refresh, 1200);
  });
}
