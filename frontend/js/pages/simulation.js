// Simulation Lab: pick a scenario and severity, trigger it, watch the agents investigate.

import { api } from "../core/api.js";
import { hasRole } from "../core/auth.js";
import { $, clear, h, mount } from "../core/dom.js";
import { label } from "../core/format.js";
import { initPage } from "../core/layout.js";
import { connect } from "../core/ws.js";
import { lineChart } from "../components/charts.js";
import { timelineItem } from "../components/timeline.js";
import { badge, card, empty, errorToast, loading, toast } from "../components/ui.js";

const STEPS = [["monitoring", "Detect"], ["anomaly_detection", "Anomalies"], ["log_analysis", "Logs"], ["rag_knowledge", "Knowledge"],
  ["root_cause", "Root cause"], ["remediation", "Remediation"], ["approval", "Approval"], ["execute", "Execute"],
  ["verification", "Verify"], ["reporting", "Report"]];

if (initPage({ title: "Simulation Lab", crumb: "Intelligence / simulation" })) {
  const state = { scenario: null, severity: "P1", mode: "synthetic", incident: null, socket: null, steps: {} };
  const scenarios = h("div", { class: "scenario-grid" }, loading(4));
  const status = h("div", { class: "stack-sm" });
  const pipeline = h("div", { class: "pipeline" });
  const feed = h("div", { class: "timeline" }, empty("Trigger a scenario to watch the investigation."));
  const result = h("div");
  const canvas = h("canvas", { "aria-label": "Generated metrics" });
  const canRun = hasRole("operator");

  const severity = h("div", { class: "segmented" }, ["P1", "P2", "P3", "P4"].map((s) =>
    h("button", { class: s === state.severity ? "active" : "", onclick: (e) => { state.severity = s; select(severity, e.target); } }, s)));
  const mode = h("div", { class: "segmented" }, [["synthetic", "Synthetic"], ["live", "Live ShopStack"]].map(([m, t]) =>
    h("button", { class: m === state.mode ? "active" : "", onclick: (e) => { state.mode = m; select(mode, e.target); } }, t)));
  const trigger = h("button", { class: "btn primary", disabled: true, onclick: run }, "Trigger incident");
  const reset = h("button", { class: "btn", onclick: resetSim, disabled: !canRun }, "Reset simulation");

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Simulation Lab"),
      h("div", { class: "lead" }, "Inject a realistic fault. The agents are not told what it is: they investigate the generated telemetry, and the hidden ground truth is compared with their diagnosis afterwards."))),
    card("1. Choose a scenario", scenarios),
    h("section", { class: "card row wrap" }, h("b", {}, "2. Severity"), severity, h("b", { style: { marginLeft: "12px" } }, "Mode"), mode,
      h("span", { class: "spacer" }), reset, trigger),
    !canRun ? h("div", { class: "callout" }, "Your role is read-only: triggering simulations needs the operator role.") : null,
    h("div", { class: "grid main-side" },
      h("section", { class: "card stack" }, h("div", { class: "card-header" }, h("h2", {}, "3. Investigation progress"), h("span", { id: "sim-link" })),
        pipeline, status, h("div", { class: "chart-box sm" }, canvas), result),
      card("Live agent events", feed)),
    card("Environment", h("div", { id: "env" }, loading(2))));

  function select(group, button) { [...group.children].forEach((b) => b.classList.remove("active")); button.classList.add("active"); }

  function renderPipeline() {
    mount(pipeline, STEPS.map(([key, text]) => h("div", { class: `step ${state.steps[key] || ""}` }, text)));
  }

  async function loadScenarios() {
    const list = await api.get("/api/simulation/scenarios");
    mount(scenarios, list.map((s) => h("button", { class: "scenario", onclick: (e) => {
      state.scenario = s.key; [...scenarios.children].forEach((c) => c.classList.remove("selected"));
      e.currentTarget.classList.add("selected"); trigger.disabled = !canRun;
    } }, h("h3", {}, s.title), h("p", {}, s.description), h("div", { class: "subtle", style: { marginTop: "6px" } }, `Symptoms appear on ${s.service}`))));
  }

  async function loadEnv() {
    try {
      const env = await api.get("/api/simulation/status");
      mount($("#env"), h("div", { class: "row wrap" },
        badge(env.live_available ? "ok" : "idle", env.live_available ? "ShopStack live: available" : "ShopStack live: not running"),
        badge("info", `Monitoring mode: ${env.monitoring_mode}`),
        env.active_faults.length ? env.active_faults.map((f) => badge(f.cleared ? "ok" : "bad", `${f.title} ${f.cleared ? "(cleared)" : "(active)"}`))
          : h("span", { class: "subtle" }, "No synthetic faults active.")));
    } catch (err) { errorToast(err); }
  }

  function stepFor(event) {
    if (event.event_type === "incident_created") return ["monitoring", "completed"];
    if (event.event_type === "approval_requested") return ["approval", "waiting"];
    if (event.event_type === "approval_approved") return ["approval", "completed"];
    if (event.event_type === "approval_rejected") return ["approval", "failed"];
    if (event.event_type === "action_executed") return ["execute", event.status === "succeeded" ? "completed" : "failed"];
    if (event.event_type === "verification") return ["verification", event.status === "recovered" ? "completed" : "failed"];
    if (event.agent && ["agent_started", "agent_completed", "agent_failed"].includes(event.event_type)) {
      return [event.agent, { agent_started: "running", agent_completed: "completed", agent_failed: "failed" }[event.event_type]];
    }
    return null;
  }

  async function run() {
    if (!state.scenario) return;
    trigger.disabled = true;
    state.steps = {};
    renderPipeline();
    clear(feed);
    clear(result);
    mount(status, h("div", { class: "row" }, h("span", { class: "dot warn pulse" }), "Injecting fault..."));
    try {
      const r = await api.post("/api/simulation/simulate", { scenario: state.scenario, severity: state.severity, mode: state.mode });
      toast(r.message, "info");
      if (!r.incident_id) {
        mount(status, h("div", { class: "callout" }, r.message));
        trigger.disabled = false;
        return;
      }
      state.incident = r.incident_id;
      mount($("#sim-link"), h("a", { class: "btn sm", href: `/pages/investigation.html?id=${r.incident_id}` }, `Open ${r.incident_code || "incident"}`));
      mount(status, h("div", { class: "row" }, h("span", { class: "dot ok pulse" }), `${r.incident_code} opened · agents investigating`));
      state.socket?.close();
      state.socket = connect(`/ws/incidents/${r.incident_id}`, { since: 0, onEvent: onEvent });
      const metrics = await api.get("/api/monitoring/metrics", { metric: "error_rate_pct", minutes: 20 });
      lineChart(canvas, Object.entries(metrics.series).map(([svc, v]) => ({ name: svc, points: v.error_rate_pct })), { unit: "%" });
      loadEnv();
    } catch (err) { errorToast(err); trigger.disabled = false; clear(status); }
  }

  async function onEvent(event) {
    feed.prepend(timelineItem(event));
    const step = stepFor(event);
    if (step) { state.steps[step[0]] = step[1]; renderPipeline(); }
    if (event.event_type === "approval_requested") {
      mount(result, h("div", { class: "callout" }, "The agents propose a recovery action that needs approval. ",
        h("a", { href: `/pages/investigation.html?id=${state.incident}` }, "Review it on the investigation page"), " or in the ",
        h("a", { href: "/pages/approvals.html" }, "Approval Center"), "."));
    }
    if (event.event_type === "workflow_completed") {
      state.steps.reporting = "completed";
      renderPipeline();
      trigger.disabled = !canRun;
      const d = await api.get(`/api/incidents/${state.incident}`);
      const sim = d.simulation;
      mount(result, h("div", { class: `callout ${d.status === "resolved" ? "info" : "bad"}` },
        h("b", {}, `${d.code} ${label(d.status)}. `),
        `Diagnosis: ${d.root_cause || "undetermined"}`, d.confidence ? ` (${Math.round(d.confidence * 100)}% confidence). ` : ". ",
        sim ? (sim.matched ? "Correct: matches the injected fault." : `Expected ${label(sim.expected_cause)}.`) : ""),
        h("div", { class: "row", style: { marginTop: "10px" } },
          h("a", { class: "btn", href: `/pages/investigation.html?id=${state.incident}` }, "Full investigation"),
          d.report_id ? h("a", { class: "btn", href: "/pages/reports.html" }, "Incident report") : null));
      loadEnv();
    }
  }

  async function resetSim() {
    try {
      const r = await api.post("/api/simulation/reset");
      toast(`Simulation reset: ${r.faults_removed} fault(s) removed`, "success");
      loadEnv();
    } catch (err) { errorToast(err); }
  }

  renderPipeline();
  loadScenarios().catch(errorToast);
  loadEnv();
}
