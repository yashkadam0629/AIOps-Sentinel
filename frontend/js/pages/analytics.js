// Analytics & Performance: trends, MTTD/MTTR, agent and remediation success, causes, services, LLM usage.

import { api } from "../core/api.js";
import { $, h, mount } from "../core/dom.js";
import { duration, num, pct } from "../core/format.js";
import { initPage } from "../core/layout.js";
import { barChart, doughnut, lineChart } from "../components/charts.js";
import { dataTable } from "../components/table.js";
import { card, errorToast, kpi, loading } from "../components/ui.js";

if (initPage({ title: "Analytics", crumb: "Insights / analytics" })) {
  const kpis = h("div", { class: "grid kpis" }, loading(2));
  const c = (name) => h("canvas", { "aria-label": name });
  const canvases = { trend: c("trend"), mttr: c("mttr"), agents: c("agents"), causes: c("causes"), services: c("services"),
    remediation: c("remediation"), severity: c("severity") };
  const llm = h("div", {}, loading(3));

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Analytics & Performance"),
      h("div", { class: "lead" }, "How quickly incidents are detected and resolved, and how well the agents perform."))),
    kpis,
    h("div", { class: "grid cols-2" },
      card("Incident trend (30 days)", h("div", { class: "chart-box" }, canvases.trend)),
      card("Mean time to resolve per day", h("div", { class: "chart-box" }, canvases.mttr))),
    h("div", { class: "grid cols-3" },
      card("Agent success rate", h("div", { class: "chart-box" }, canvases.agents)),
      card("Remediation outcomes", h("div", { class: "chart-box" }, canvases.remediation)),
      card("Incidents by severity", h("div", { class: "chart-box" }, canvases.severity))),
    h("div", { class: "grid cols-2" },
      card("Most common root causes", h("div", { class: "chart-box" }, canvases.causes)),
      card("Most affected services", h("div", { class: "chart-box" }, canvases.services))),
    card("LLM token consumption and estimated cost", llm));

  async function load() {
    try {
      const [o, trends, agents, causes, services, remediation, usage, sev] = await Promise.all([
        api.get("/api/analytics/overview"), api.get("/api/analytics/trends"), api.get("/api/analytics/agents"),
        api.get("/api/analytics/causes"), api.get("/api/analytics/services"), api.get("/api/analytics/remediation"),
        api.get("/api/analytics/llm-usage"), api.get("/api/analytics/severity")]);
      mount(kpis,
        kpi("MTTD", duration(o.mttd_seconds), { tone: "accent", foot: "simulated faults: onset to detection" }),
        kpi("MTTR", duration(o.mttr_seconds), { tone: "accent", foot: "detection to verified recovery" }),
        kpi("Resolved", num(o.resolved_incidents, 0), { tone: "ok", foot: `of ${o.total_incidents} incidents` }),
        kpi("Escalated", num(o.escalated_incidents, 0), { tone: o.escalated_incidents ? "warn" : "", foot: "handed to engineers" }),
        kpi("Diagnosis accuracy", pct(o.diagnosis_accuracy), { tone: "ok", foot: `${o.scored_simulations} scored simulations` }),
        kpi("LLM tokens", num(usage.total_tokens, 0), { foot: usage.all_models_priced ? `≈ $${num(usage.estimated_cost_usd, 4)}` : "cost: not priced" }));

      barChart(canvases.trend, trends.map((t) => t.day.slice(5)), [
        { label: "Incidents", data: trends.map((t) => t.incidents) }, { label: "P1", data: trends.map((t) => t.p1), color: "#f43f5e" }]);
      lineChart(canvases.mttr, [{ name: "MTTR (min)", points: trends.map((t) => [t.day, t.mttr_seconds ? t.mttr_seconds / 60 : 0]) }], { unit: " min" });
      barChart(canvases.agents, agents.map((a) => a.agent.replace(/_/g, " ")), [{ label: "Success %", data: agents.map((a) => Math.round((a.success_rate || 0) * 100)) }], { horizontal: true });
      barChart(canvases.remediation, remediation.map((r) => r.action.replace(/_/g, " ")), [
        { label: "Recovered", data: remediation.map((r) => r.recovered), color: "#10b981" },
        { label: "Not recovered", data: remediation.map((r) => r.attempts - r.recovered - r.rejected), color: "#f59e0b" },
        { label: "Rejected", data: remediation.map((r) => r.rejected), color: "#f43f5e" }], { stacked: true, horizontal: true });
      const sevKeys = ["P1", "P2", "P3", "P4"];
      doughnut(canvases.severity, sevKeys, sevKeys.map((k) => sev[k] || 0), ["#f43f5e", "#f59e0b", "#eab308", "#64748b"]);
      barChart(canvases.causes, causes.map((x) => x.root_cause), [{ label: "Incidents", data: causes.map((x) => x.incidents) }], { horizontal: true });
      barChart(canvases.services, services.map((x) => x.service), [{ label: "Incidents", data: services.map((x) => x.incidents), color: "#a78bfa" }]);

      mount(llm, h("p", { class: "subtle" }, usage.note), dataTable([
        { key: "provider", label: "Provider", sortable: true }, { key: "model", label: "Model" }, { key: "agent", label: "Agent", sortable: true },
        { key: "calls", label: "Calls", sortable: true }, { key: "prompt_tokens", label: "Prompt tokens", sortable: true, render: (r) => num(r.prompt_tokens, 0) },
        { key: "completion_tokens", label: "Completion tokens", sortable: true, render: (r) => num(r.completion_tokens, 0) },
        { key: "avg_latency_ms", label: "Avg latency", render: (r) => `${num(r.avg_latency_ms, 0)} ms` },
        { key: "estimated_cost_usd", label: "Est. cost", render: (r) => (r.estimated_cost_usd === null ? "not priced" : `$${num(r.estimated_cost_usd, 4)}`) },
      ], usage.items, { emptyText: "No LLM calls recorded yet." }));
    } catch (err) { errorToast(err); }
  }

  load();
}
