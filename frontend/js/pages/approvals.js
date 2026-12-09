// Approval Center: pending remediation approvals with evidence, risks and decision controls.

import { api } from "../core/api.js";
import { hasRole } from "../core/auth.js";
import { $, h, mount } from "../core/dom.js";
import { ago, dateTime, label } from "../core/format.js";
import { initPage, onLiveEvent } from "../core/layout.js";
import { dataTable } from "../components/table.js";
import { badge, card, confidence, empty, errorToast, loading, modal, severity, toast } from "../components/ui.js";

if (initPage({ title: "Approval Center", crumb: "Operations / approvals" })) {
  const pending = h("div", { class: "stack" }, loading(4));
  const history = h("div", {}, loading(3));

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Approval Center"),
      h("div", { class: "lead" }, "Remediation actions waiting for a human decision. High-risk actions always need an approver."))),
    pending,
    card("Decision history", history));

  async function load() {
    try {
      const [open, decided] = await Promise.all([api.get("/api/approvals", { status: "pending" }), api.get("/api/approvals", { status: "all" })]);
      mount(pending, open.length ? open.map(renderRequest) : card("Pending approvals", empty("Nothing is waiting for approval.")));
      mount(history, dataTable([
        { key: "incident", label: "Incident", render: (r) => h("a", { href: `/pages/investigation.html?id=${r.incident.id}` }, r.incident.code) },
        { key: "action", label: "Action", render: (r) => h("code", {}, `${r.action?.action_id}(${r.action?.target})`) },
        { key: "status", label: "Decision", render: (r) => badge(r.status) },
        { key: "decided_by", label: "By", render: (r) => r.decided_by || "-" },
        { key: "comment", label: "Comment", render: (r) => r.comment || "-" },
        { key: "decided_at", label: "When", render: (r) => dateTime(r.decided_at || r.requested_at) },
      ], decided.filter((r) => r.status !== "pending"), { emptyText: "No decisions yet." }));
    } catch (err) { errorToast(err); }
  }

  function renderRequest(r) {
    const allowed = r.required_role === "operator" ? hasRole("operator") : hasRole("approver");
    return h("section", { class: "card", style: { borderColor: "rgba(245,158,11,.45)" } },
      h("div", { class: "card-header" }, severity(r.incident.severity),
        h("h2", {}, h("a", { href: `/pages/investigation.html?id=${r.incident.id}` }, r.incident.code), ` · ${r.incident.title}`),
        badge(r.action.tier === "high_risk" ? "bad" : "warn", label(r.action.tier)),
        h("span", { class: "subtle" }, `requested ${ago(r.requested_at)}`)),
      h("div", { class: "grid cols-2" },
        h("dl", { class: "kv" },
          h("dt", {}, "Proposed action"), h("dd", {}, h("code", {}, `${r.action.action_id}(${r.action.target}${r.action.params?.script ? ", " + r.action.params.script : ""})`)),
          h("dt", {}, "Diagnosis"), h("dd", {}, r.incident.root_cause || "-", confidence(r.incident.confidence)),
          h("dt", {}, "Why"), h("dd", {}, r.rationale),
          h("dt", {}, "Expected outcome"), h("dd", {}, r.expected_outcome || "-"),
          h("dt", {}, "Potential risks"), h("dd", {}, h("ul", { style: { margin: 0, paddingLeft: "18px" } }, r.risks.map((x) => h("li", {}, x)))),
          h("dt", {}, "Required role"), h("dd", {}, r.required_role)),
        h("div", { class: "stack-sm" }, h("b", {}, "Supporting evidence"),
          r.evidence.length ? r.evidence.map((e) => h("div", { class: "evidence" }, h("div", { class: "ev-head" }, badge("info", label(e.kind))),
            h("div", { class: "ev-body" }, e.content))) : h("span", { class: "muted" }, "-"))),
      h("div", { class: "row", style: { marginTop: "14px" } }, h("span", { class: "spacer" }),
        allowed ? [h("button", { class: "btn danger", onclick: () => decide(r, "reject") }, "Reject"),
          h("button", { class: "btn success", onclick: () => decide(r, "approve") }, "Approve")]
          : h("span", { class: "muted" }, `Requires the ${r.required_role} role.`)));
  }

  async function decide(r, kind) {
    const comment = h("textarea", { class: "input", placeholder: "Comment for the audit log (optional)" });
    const ok = await modal({ title: `${kind === "approve" ? "Approve" : "Reject"} ${r.action.action_id} on ${r.action.target}?`, body: comment,
      actions: [{ label: "Cancel", value: false }, { label: kind === "approve" ? "Approve" : "Reject", kind: kind === "approve" ? "success" : "danger", value: true }] });
    if (!ok) return;
    try {
      await api.post(`/api/approvals/${r.id}/${kind}`, { comment: comment.value || null });
      toast(kind === "approve" ? "Approved: the remediation agent is executing" : "Rejected: the incident is escalated", "success");
      load();
    } catch (err) { errorToast(err); }
  }

  load();
  onLiveEvent((e) => { if (e.event_type.startsWith("approval")) load(); });
}
