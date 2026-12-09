// Incident Investigation: the full agent investigation, live.

import { api, download, openHtml } from "../core/api.js";
import { hasRole } from "../core/auth.js";
import { $, clear, h, mount } from "../core/dom.js";
import { agentLabel, dateTime, duration, label, num, time } from "../core/format.js";
import { initPage } from "../core/layout.js";
import { connect } from "../core/ws.js";
import { dependencyGraph } from "../components/dependency-graph.js";
import { dataTable } from "../components/table.js";
import { evidenceCard, timelineItem } from "../components/timeline.js";
import { badge, card, confidence, empty, errorToast, loading, modal, severity, toast } from "../components/ui.js";

const id = new URLSearchParams(window.location.search).get("id");

if (initPage({ title: "Incident Investigation", crumb: "Incidents / investigation" })) {
  const content = $("#content");
  if (!id) {
    mount(content, card("No incident selected", h("p", {}, h("a", { href: "/pages/incidents.html" }, "Choose an incident"))));
  } else {
    const header = h("div", {}, loading(2));
    const approvalBox = h("div");
    const timeline = h("div", { class: "timeline" }, loading(6));
    const panel = h("div", { class: "stack" }, loading(8));
    const tabs = h("div", { class: "segmented", role: "tablist" });
    let detail = null;
    let evidence = [];
    let events = [];
    let tab = "analysis";
    let agentFilter = null;

    mount(content, header, approvalBox,
      h("div", { class: "grid side-main" },
        card("Agent timeline", timeline, [h("span", { class: "subtle", id: "tl-live" }, "")]),
        h("section", { class: "card stack" }, h("div", { class: "row wrap" }, tabs, h("span", { class: "spacer" }),
          h("span", { class: "subtle", id: "filter-note" })), panel)));

    const TABS = [["analysis", "Root cause"], ["evidence", "Evidence"], ["signals", "Metrics & logs"],
      ["knowledge", "Knowledge"], ["remediation", "Remediation"], ["impact", "Impact"]];

    function renderTabs() {
      mount(tabs, TABS.map(([key, text]) => h("button", { class: tab === key ? "active" : "", role: "tab",
        onclick: () => { tab = key; renderTabs(); renderPanel(); } }, text)));
    }

    async function load() {
      try {
        [detail, evidence] = await Promise.all([api.get(`/api/incidents/${id}`), api.get(`/api/incidents/${id}/evidence`)]);
        renderHeader();
        renderApproval();
        renderPanel();
      } catch (err) { errorToast(err); }
    }

    async function loadTimeline() {
      events = await api.get(`/api/incidents/${id}/timeline`);
      renderTimeline();
      return events.length ? events[events.length - 1].seq : 0;
    }

    function renderHeader() {
      const d = detail;
      const actions = [];
      if (d.report_id) {
        actions.push(h("button", { class: "btn", onclick: () => openHtml(`/api/reports/${d.report_id}/html`).catch(errorToast) }, "View report"));
        actions.push(h("button", { class: "btn", onclick: () => download(`/api/reports/${d.report_id}/pdf`, `${d.code}.pdf`).catch(errorToast) }, "PDF"));
      }
      const closed = ["resolved", "escalated", "failed"].includes(d.status);
      if (closed && d.simulation && hasRole("operator")) {
        actions.push(h("button", { class: "btn", onclick: replay }, "Replay"));
      }
      if (d.report_id && d.status === "resolved" && hasRole("operator")) {
        actions.push(h("button", { class: "btn", onclick: generateRunbook }, "Draft runbook"));
      }
      mount(header, h("div", { class: "page-head" },
        h("div", {},
          h("div", { class: "row wrap" }, h("span", { class: "mono muted" }, d.code), severity(d.severity), badge(d.status),
            d.mode !== "live" ? badge("idle", `${d.mode}`) : null),
          h("h1", { style: { marginTop: "6px" } }, d.title),
          h("div", { class: "lead" }, d.description)),
        h("div", { class: "spacer" }), ...actions),
      h("div", { class: "grid cols-4", style: { marginTop: "12px" } },
        miniStat("Detected", dateTime(d.detected_at)),
        miniStat("Resolution time", d.resolution_seconds !== null ? duration(d.resolution_seconds) : (closed ? "-" : "in progress")),
        miniStat("Priority score", num(d.priority_score, 0)),
        miniStat("Affected", d.affected_services.join(", ") || "-")),
      d.workflow?.escalation_reason && d.status === "escalated"
        ? h("div", { class: "callout bad", style: { marginTop: "12px" } }, `Escalated: ${d.workflow.escalation_reason}`) : null,
      d.simulation && d.simulation.matched !== null
        ? h("div", { class: `callout ${d.simulation.matched ? "info" : "bad"}`, style: { marginTop: "12px" } },
            `Simulation check: agents diagnosed ${label(d.simulation.diagnosed_cause)}; the injected fault was ${label(d.simulation.expected_cause)}. `,
            d.simulation.matched ? "Diagnosis correct." : "Diagnosis did not match.")
        : null);
    }

    function miniStat(k, v) {
      return h("div", { class: "card", style: { padding: "12px 14px" } }, h("div", { class: "kpi-label" }, k), h("div", { style: { fontWeight: 600, marginTop: "2px" } }, v));
    }

    function renderApproval() {
      const pending = detail.approvals.find((a) => a.status === "pending");
      if (!pending) { clear(approvalBox); return; }
      const canDecide = pending.required_role === "operator" ? hasRole("operator") : hasRole("approver");
      mount(approvalBox, h("section", { class: "card", style: { borderColor: "rgba(245,158,11,.5)" } },
        h("div", { class: "card-header" }, h("span", { class: "dot warn pulse" }), h("h2", {}, "Approval required"),
          badge(pending.action.tier === "high_risk" ? "bad" : "warn", label(pending.action.tier)),
          h("span", { class: "subtle" }, `requires ${pending.required_role}`)),
        h("dl", { class: "kv" },
          h("dt", {}, "Proposed action"), h("dd", {}, h("code", {}, `${pending.action.action_id}(${pending.action.target}${pending.action.params?.script ? ", " + pending.action.params.script : ""})`)),
          h("dt", {}, "Why"), h("dd", {}, pending.rationale),
          h("dt", {}, "Expected outcome"), h("dd", {}, pending.expected_outcome || "-"),
          h("dt", {}, "Risks"), h("dd", {}, h("ul", { style: { margin: 0, paddingLeft: "18px" } }, pending.risks.map((r) => h("li", {}, r)))),
          h("dt", {}, "Evidence"), h("dd", {}, evidence.filter((e) => pending.evidence_keys.includes(e.key)).slice(0, 4).map((e) => h("div", { class: "subtle" }, `• ${e.content}`)))),
        h("div", { class: "row", style: { marginTop: "14px" } }, h("span", { class: "spacer" }),
          canDecide ? [
            h("button", { class: "btn danger", onclick: () => decide("reject") }, "Reject"),
            h("button", { class: "btn success", onclick: () => decide("approve") }, "Approve and execute"),
          ] : h("span", { class: "muted" }, `Your role cannot decide this request (needs ${pending.required_role}).`))));
    }

    async function decide(kind) {
      const comment = h("textarea", { class: "input", placeholder: "Comment for the audit log (optional)" });
      const ok = await modal({ title: kind === "approve" ? "Approve this action?" : "Reject this action?",
        body: h("div", { class: "stack-sm" }, h("p", { class: "muted" }, kind === "approve"
          ? "The remediation agent will execute the allow-listed action and then verify recovery."
          : "The action will not run. The incident is escalated to an engineer."), comment),
        actions: [{ label: "Cancel", value: false }, { label: kind === "approve" ? "Approve" : "Reject", kind: kind === "approve" ? "success" : "danger", value: true }] });
      if (!ok) return;
      try {
        await api.post(`/api/incidents/${id}/${kind}`, { comment: comment.value || null });
        toast(kind === "approve" ? "Approved. Executing..." : "Rejected.", "success");
        load();
      } catch (err) { errorToast(err); }
    }

    async function replay() {
      try {
        const r = await api.post(`/api/incidents/${id}/replay`);
        toast(`Replay started as ${r.incident_code || "a new incident"}`, "success");
        if (r.incident_id) window.location.href = `/pages/investigation.html?id=${r.incident_id}`;
      } catch (err) { errorToast(err); }
    }

    async function generateRunbook() {
      try {
        const r = await api.post(`/api/knowledge/runbooks/generate/${id}`);
        toast(`Runbook draft "${r.title}" created for review in the Knowledge Base.`, "success", 7000);
      } catch (err) { errorToast(err); }
    }

    function renderTimeline() {
      mount(timeline, events.length ? events.map((e) => timelineItem(e, {
        selected: agentFilter && e.agent === agentFilter,
        onSelect: (ev) => { agentFilter = agentFilter === ev.agent ? null : ev.agent; tab = "evidence"; renderTabs(); renderTimeline(); renderPanel(); },
      })) : empty("No events yet"));
    }

    function renderPanel() {
      if (!detail) return;
      $("#filter-note").textContent = agentFilter && tab === "evidence" ? `Showing evidence from ${agentLabel(agentFilter)} (click again to clear)` : "";
      const w = detail.workflow || {};
      const views = {
        analysis: () => analysisView(w),
        evidence: () => evidenceView(),
        signals: () => signalsView(w),
        knowledge: () => knowledgeView(w),
        remediation: () => remediationView(w),
        impact: () => impactView(),
      };
      mount(panel, views[tab]());
    }

    function analysisView(w) {
      const rca = w.rca;
      if (!rca) return empty(["resolved", "escalated"].includes(detail.status) && detail.root_cause_analyses.length
        ? "See the stored analysis below." : "Root cause analysis has not run yet.");
      const index = Object.fromEntries(evidence.map((e) => [e.key, e]));
      return h("div", { class: "stack" },
        h("div", { class: "row wrap" }, h("div", {}, h("div", { class: "kpi-label" }, "Most likely root cause"),
          h("h2", { style: { fontSize: "20px", marginTop: "4px" } }, rca.primary_cause),
          h("div", { class: "subtle" }, `Target service: ${rca.target_service || "-"} · analysis round ${(w.counters || {}).rca_rounds || 1}`)),
          h("span", { class: "spacer" }), h("div", { style: { minWidth: "180px" } }, h("div", { class: "kpi-label" }, "Confidence"), confidence(rca.confidence),
            h("div", { class: "subtle" }, rca.sufficient_evidence ? "Sufficient evidence to act" : "Not enough evidence to act"))),
        h("div", { class: "callout info" }, rca.investigation_summary),
        rca.missing_information?.length ? h("div", { class: "callout" }, h("b", {}, "Missing information: "), rca.missing_information.join("; ")) : null,
        h("h3", {}, "Hypotheses considered"),
        dataTable([
          { key: "label", label: "Cause" },
          { key: "confidence", label: "Confidence", render: (r) => confidence(r.confidence) },
          { key: "supporting", label: "Supporting", render: (r) => r.supporting.length },
          { key: "contradicting", label: "Against", render: (r) => r.contradicting.length },
          { key: "reasoning", label: "Reasoning", render: (r) => h("span", { class: "subtle" }, r.reasoning) },
        ], (rca.ranked || []).filter((r) => r.confidence > 0).slice(0, 6)),
        h("h3", {}, "Supporting evidence"),
        h("div", {}, (rca.supporting_evidence || []).map((k) => index[k]).filter(Boolean).slice(0, 8).map(evidenceCard)),
        (rca.contradicting_evidence || []).length ? [h("h3", {}, "Evidence against"),
          h("div", {}, rca.contradicting_evidence.map((k) => index[k]).filter(Boolean).map(evidenceCard))] : null,
        (w.diagnostics || []).length ? [h("h3", {}, "Diagnostics run"), dataTable([
          { key: "action_id", label: "Check" }, { key: "service", label: "Service" },
          { key: "detail", label: "Result" }], w.diagnostics)] : null);
    }

    function evidenceView() {
      const list = agentFilter ? evidence.filter((e) => e.produced_by === agentFilter) : evidence;
      const kinds = [...new Set(list.map((e) => e.kind))];
      return list.length ? h("div", { class: "stack-sm" },
        h("div", { class: "subtle" }, `${list.length} evidence items · ${kinds.join(", ")}`), list.map(evidenceCard))
        : empty("No evidence recorded for this selection.");
    }

    function signalsView(w) {
      const alert = w.monitoring || {};
      const anomalies = w.anomalies?.anomalies || [];
      const logs = w.logs || {};
      return h("div", { class: "stack" },
        h("h3", {}, "Monitoring findings"),
        dataTable([
          { key: "service", label: "Service" }, { key: "metric", label: "Metric" },
          { key: "value", label: "Value", render: (r) => num(r.value, 2) },
          { key: "threshold", label: "Threshold", render: (r) => num(r.threshold, 2) },
          { key: "observed_at", label: "Observed", render: (r) => time(r.observed_at) }], detail.alerts),
        h("h3", {}, "Anomaly detection"),
        w.anomalies?.explanation ? h("p", { class: "muted" }, w.anomalies.explanation) : null,
        dataTable([
          { key: "service", label: "Service" }, { key: "metric", label: "Metric" }, { key: "method", label: "Method" },
          { key: "value", label: "Now", render: (r) => num(r.value, 2) }, { key: "baseline", label: "Baseline", render: (r) => num(r.baseline, 2) },
          { key: "score", label: "Score", render: (r) => num(r.score, 2) }], anomalies, { emptyText: "No anomalies" }),
        h("h3", {}, "Log analysis"),
        logs.summary ? h("p", { class: "muted" }, logs.summary) : null,
        dataTable([
          { key: "count", label: "Count" }, { key: "level", label: "Level", render: (r) => badge(r.level === "ERROR" ? "bad" : "warn", r.level) },
          { key: "category", label: "Category", render: (r) => label(r.category) },
          { key: "services", label: "Services", render: (r) => r.services.join(", ") },
          { key: "sample_message", label: "Sample", render: (r) => h("code", {}, r.sample_message) }], logs.error_patterns || [], { emptyText: "No error patterns" }),
        alert.description ? h("p", { class: "subtle" }, `Alert: ${alert.description}`) : null);
    }

    function knowledgeView(w) {
      const hits = w.knowledge?.hits || [];
      return h("div", { class: "stack" },
        h("div", { class: "callout info" }, "Retrieved documents and past incidents are historical context. They can raise confidence slightly but never prove the current cause."),
        w.knowledge?.summary ? h("p", { class: "muted" }, w.knowledge.summary) : null,
        hits.length ? hits.map((k) => h("div", { class: "evidence historical" },
          h("div", { class: "ev-head" }, badge(k.source_type === "incident" ? "warn" : "info", label(k.source_type)), h("b", {}, k.title),
            h("span", { class: "spacer" }), h("span", { class: "subtle" }, `similarity ${num(k.similarity, 2)}`)),
          k.root_cause ? h("div", { class: "ev-body" }, `Past root cause: ${label(k.root_cause)}`) : null,
          k.resolution_steps?.length ? h("div", { class: "subtle" }, `Resolution: ${k.resolution_steps.join("; ")}`) : null,
          k.shared_patterns?.length ? h("div", { class: "subtle" }, `Shared error patterns: ${k.shared_patterns.length}`) : null,
          h("div", { class: "ev-body muted" }, k.snippet.slice(0, 320)),
          h("div", { class: "ev-ref" }, `${k.source}${k.page ? ` p.${k.page}` : ""}`))) : empty("Nothing similar was found."));
    }

    function remediationView(w) {
      const ver = w.verification;
      return h("div", { class: "stack" },
        w.plan?.summary ? h("p", { class: "muted" }, w.plan.summary) : null,
        dataTable([
          { key: "action_id", label: "Action", render: (r) => h("code", {}, r.action_id) },
          { key: "tier", label: "Risk", render: (r) => badge(r.tier === "high_risk" ? "bad" : r.tier === "low_risk" ? "warn" : "ok", label(r.tier)) },
          { key: "target", label: "Target" },
          { key: "status", label: "Status", render: (r) => badge(r.status) },
          { key: "approved_by", label: "Approved by", render: (r) => r.auto ? "policy (automatic)" : (r.approved_by || "-") },
          { key: "verified", label: "Recovered", render: (r) => r.verified === null ? "-" : badge(r.verified ? "ok" : "bad", r.verified ? "yes" : "no") },
          { key: "detail", label: "Result", render: (r) => h("span", { class: "subtle" }, r.detail || "-") },
        ], detail.actions, { emptyText: "No remediation proposed yet." }),
        ver ? h("div", { class: `callout ${ver.recovered ? "info" : "bad"}` }, h("b", {}, ver.recovered ? "Recovery verified. " : "Not recovered. "), ver.detail) : null,
        ver?.checks?.length ? dataTable([
          { key: "service", label: "Service" }, { key: "metric", label: "Metric" },
          { key: "values", label: "Last samples", render: (r) => r.values.map((v) => num(v, 1)).join(" · ") },
          { key: "threshold", label: "Recovery threshold", render: (r) => num(r.threshold, 1) },
          { key: "passed", label: "Pass", render: (r) => badge(r.passed ? "ok" : "bad", r.passed ? "pass" : "fail") }], ver.checks) : null,
        detail.approvals.length ? [h("h3", {}, "Approval history"), dataTable([
          { key: "action", label: "Action", render: (r) => r.action ? `${r.action.action_id}(${r.action.target})` : "-" },
          { key: "status", label: "Decision", render: (r) => badge(r.status) },
          { key: "decided_by", label: "By" }, { key: "comment", label: "Comment" },
          { key: "decided_at", label: "When", render: (r) => dateTime(r.decided_at) }], detail.approvals)] : null);
    }

    function impactView() {
      const wrap = h("div", {}, loading(3));
      api.get("/api/monitoring/dependencies").then((g) => {
        const status = Object.fromEntries(g.nodes.map((n) => [n.id, detail.affected_services.includes(n.id) ? "critical" : "healthy"]));
        mount(wrap, dependencyGraph(g, status, new Set(detail.dependency_impact)),
          h("p", { class: "muted", style: { marginTop: "10px" } },
            `Directly affected: ${detail.affected_services.join(", ")}. Potentially impacted upstream: ${detail.dependency_impact.join(", ") || "none"}.`),
          detail.recent_deployments.length ? h("div", { class: "callout" }, "Recent deployments before detection: ",
            detail.recent_deployments.map((d) => `${d.service} ${d.version} (${dateTime(d.deployed_at)})`).join("; ")) : h("p", { class: "subtle" }, "No deployments to affected services in the 2 hours before detection."));
      }).catch(errorToast);
      return wrap;
    }

    renderTabs();
    await load();
    const lastSeq = await loadTimeline().catch(() => 0);
    let pending;
    connect(`/ws/incidents/${id}`, {
      since: lastSeq,
      onStatus: (s) => { $("#tl-live").textContent = s === "live" ? "● live" : s; },
      onEvent: (event) => {
        if (event.seq && events.some((e) => e.seq === event.seq)) return;
        events.push({ seq: event.seq, ts: event.ts, agent: event.agent, event_type: event.event_type, summary: event.summary, status: event.status });
        renderTimeline();
        clearTimeout(pending);
        pending = setTimeout(load, 700);
      },
    });
  }
}
