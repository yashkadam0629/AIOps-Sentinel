// Incident Management: search, filters, server-side sorting and paging.

import { api } from "../core/api.js";
import { $, h, mount } from "../core/dom.js";
import { dateTime, duration } from "../core/format.js";
import { initPage, onLiveEvent } from "../core/layout.js";
import { dataTable } from "../components/table.js";
import { badge, confidence, errorToast, loading, severity } from "../components/ui.js";

if (initPage({ title: "Incidents", crumb: "Incident management" })) {
  const params = new URLSearchParams(window.location.search);
  const state = { q: params.get("q") || "", severity: "", status: "", service: params.get("service") || "",
    sort: "detected_at", order: "desc", page: 1, pageSize: 25 };

  const results = h("div", {}, loading(6));
  const pager = h("div", { class: "row" });
  const search = h("input", { class: "input", type: "search", placeholder: "Search ID, title or root cause", value: state.q,
    style: { minWidth: "260px", flex: "1" } });
  const select = (name, options) => h("select", { class: "input", "aria-label": name, onchange: (e) => { state[name] = e.target.value; state.page = 1; load(); } },
    options.map(([v, t]) => h("option", { value: v }, t)));

  mount($("#content"),
    h("div", { class: "page-head" }, h("div", {}, h("h1", {}, "Incidents"),
      h("div", { class: "lead" }, "Every incident detected, investigated and resolved by the platform."))),
    h("section", { class: "card stack" },
      h("div", { class: "row wrap" }, search,
        select("severity", [["", "All severities"], ["P1", "P1 Critical"], ["P2", "P2 High"], ["P3", "P3 Medium"], ["P4", "P4 Low"]]),
        select("status", [["", "All statuses"], ["active", "Active"], ["awaiting_approval", "Awaiting approval"],
          ["resolved", "Resolved"], ["escalated", "Escalated"], ["failed", "Failed"]]),
        select("service", [["", "All services"], ...["payment-api", "orders-api", "auth-service", "payment-gateway", "shop-db"].map((s) => [s, s])])),
      results, pager));

  let debounce;
  search.addEventListener("input", () => { clearTimeout(debounce); debounce = setTimeout(() => { state.q = search.value; state.page = 1; load(); }, 300); });
  if (state.service) $("select[aria-label=service]").value = state.service;

  async function load() {
    try {
      const query = { q: state.q, severity: state.severity || undefined, service: state.service || undefined,
        sort: state.sort, order: state.order, page: state.page, page_size: state.pageSize };
      if (state.status === "active") query.active = true; else if (state.status) query.status = state.status;
      const data = await api.get("/api/incidents", query);
      mount(results, dataTable([
        { key: "code", label: "Incident ID", sortable: true, render: (r) => h("span", { class: "mono" }, r.code) },
        { key: "title", label: "Title", render: (r) => h("div", {}, h("div", {}, r.title),
          r.mode !== "live" ? h("div", { class: "subtle" }, `${r.mode} run`) : null) },
        { key: "severity", label: "Severity", sortable: true, render: (r) => severity(r.severity) },
        { key: "service", label: "Affected service", render: (r) => r.affected_services.join(", ") || r.service || "-" },
        { key: "status", label: "Status", sortable: true, render: (r) => badge(r.status) },
        { key: "priority", label: "Priority", sortable: true, render: (r) => h("span", { class: "mono" }, r.priority_score.toFixed(0)) },
        { key: "root_cause", label: "Root cause", render: (r) => r.root_cause ? h("div", {}, r.root_cause, confidence(r.confidence)) : "-" },
        { key: "detected_at", label: "Detected", sortable: true, render: (r) => dateTime(r.detected_at) },
        { key: "resolution", label: "Resolution time", render: (r) => duration(r.resolution_seconds) },
      ], data.items, {
        sort: { key: state.sort, order: state.order },
        onSort: (key, order) => { state.sort = key; state.order = order; load(); },
        onRowClick: (r) => { window.location.href = `/pages/investigation.html?id=${r.id}`; },
        emptyText: "No incidents match these filters.",
      }));
      const pages = Math.max(1, Math.ceil(data.total / state.pageSize));
      mount(pager, h("span", { class: "muted" }, `${data.total} incidents`), h("span", { class: "spacer" }),
        h("button", { class: "btn sm", disabled: state.page <= 1, onclick: () => { state.page -= 1; load(); } }, "Previous"),
        h("span", { class: "subtle" }, `Page ${state.page} of ${pages}`),
        h("button", { class: "btn sm", disabled: state.page >= pages, onclick: () => { state.page += 1; load(); } }, "Next"));
    } catch (err) { errorToast(err); }
  }

  load();
  let pending;
  onLiveEvent((e) => {
    if (["incident_created", "status_changed", "workflow_completed"].includes(e.event_type)) {
      clearTimeout(pending); pending = setTimeout(load, 800);
    }
  });
}
