// Agent Control Center: the eight agents, their status, statistics and recent activity.

import { api } from "../core/api.js";
import { $, h, icon, mount } from "../core/dom.js";
import { ago, duration, num, pct } from "../core/format.js";
import { initPage, onLiveEvent } from "../core/layout.js";
import { badge, card, errorToast, loading } from "../components/ui.js";

const ICON = { monitoring: "monitoring", anomaly_detection: "analytics", log_analysis: "reports", rag_knowledge: "knowledge",
  root_cause: "search", remediation: "approvals", reporting: "reports", predictive_analysis: "monitoring" };

if (initPage({ title: "Agent Control Center", crumb: "Intelligence / agents" })) {
  const grid = h("div", { class: "grid cols-2" }, loading(6));
  const graph = h("pre", { class: "code" }, "Loading workflow...");
  const live = new Map();

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Agent Control Center"),
      h("div", { class: "lead" }, "Eight specialised agents connected by a LangGraph workflow. Status updates live."))),
    grid,
    card("Workflow definition (generated from the compiled LangGraph)", graph));

  async function load() {
    try {
      const agents = await api.get("/api/agents/status");
      mount(grid, agents.map((a) => {
        const status = live.get(a.name) || a.status;
        return h("section", { class: "card agent-card" },
          h("div", { class: "agent-head" }, h("div", { class: "agent-icon" }, icon(ICON[a.name] || "agents")),
            h("div", { style: { flex: 1 } }, h("h2", {}, a.display_name), h("div", { class: "subtle" }, a.name)),
            badge(status, status === "waiting_for_approval" ? `Waiting for approval (${a.pending_approvals})` : undefined)),
          h("p", { class: "muted", style: { margin: 0 } }, a.responsibility),
          h("div", { class: "agent-stats" },
            h("div", {}, h("b", {}, num(a.executions, 0)), h("span", {}, "executions")),
            h("div", {}, h("b", {}, pct(a.success_rate)), h("span", {}, "success rate")),
            h("div", {}, h("b", {}, a.avg_duration_ms !== null ? duration(a.avg_duration_ms / 1000) : "-"), h("span", {}, "avg time"))),
          h("div", { class: "subtle" }, `Last execution: ${a.last_execution ? ago(a.last_execution) : "never"}`),
          a.recent.length ? h("div", { class: "feed", style: { maxHeight: "160px" } }, a.recent.slice(0, 5).map((r) =>
            h("div", { class: "feed-item" }, h("div", { class: "feed-time" }, ago(r.ts)),
              h("div", {}, badge(r.status), " ", r.summary || "",
                r.incident_id ? h("a", { href: `/pages/investigation.html?id=${r.incident_id}`, style: { marginLeft: "6px" } }, "incident") : null))))
            : h("div", { class: "subtle" }, "No activity yet."));
      }));
    } catch (err) { errorToast(err); }
  }

  api.get("/api/graph/mermaid").then((g) => { graph.textContent = g.mermaid; }).catch(errorToast);
  load();
  setInterval(load, 20000);
  let pending;
  onLiveEvent((e) => {
    if (e.agent && e.status) live.set(e.agent, e.status === "waiting_approval" ? "waiting_for_approval" : e.status);
    clearTimeout(pending);
    pending = setTimeout(load, 600);
  });
}
