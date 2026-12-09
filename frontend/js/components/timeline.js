// Agent timeline and evidence cards for the investigation page.

import { h } from "../core/dom.js";
import { agentLabel, label, time } from "../core/format.js";
import { badge } from "./ui.js";

const STATE_BY_EVENT = {
  agent_started: "running", agent_completed: "completed", agent_failed: "failed", node_failed: "failed",
  approval_requested: "waiting", approval_approved: "completed", approval_rejected: "failed",
  action_executed: "completed", escalated: "failed", workflow_completed: "completed", incident_created: "completed",
  diagnostics_completed: "completed",
};

export function timelineItem(event, { selected = false, onSelect } = {}) {
  let state = STATE_BY_EVENT[event.event_type] || "";
  if (event.event_type === "verification") state = event.status === "recovered" ? "ok" : "bad";
  if (event.event_type === "action_executed" && event.status && event.status !== "succeeded") state = "bad";
  return h("div", { class: `tl-item ${state} ${onSelect ? "selectable" : ""} ${selected ? "selected" : ""}`,
    onclick: onSelect ? () => onSelect(event) : null },
    h("span", { class: "tl-icon" }),
    h("div", { class: "tl-title" }, event.agent ? agentLabel(event.agent) : label(event.event_type),
      h("span", { class: "subtle" }, label(event.event_type))),
    h("div", { class: "tl-meta" }, time(event.ts)),
    event.summary ? h("div", { class: "tl-body" }, event.summary) : null);
}

export function evidenceCard(e) {
  return h("div", { class: `evidence ${e.is_current === false ? "historical" : ""}` },
    h("div", { class: "ev-head" },
      badge(e.is_current === false ? "pending" : "info", label(e.kind)),
      e.service ? h("span", { class: "subtle" }, e.service) : null,
      ...(e.signals || []).map((s) => h("span", { class: "badge idle" }, s)),
      e.is_current === false ? h("span", { class: "subtle" }, "historical context, not proof") : null),
    h("div", { class: "ev-body" }, e.content),
    h("div", { class: "ev-ref" }, `${e.key} · ${e.source_ref}`));
}
