// Shared page shell: sidebar navigation, top bar (connection, mode, user) and the
// live connection used for badges. Every page calls `initPage()` first.

import { api } from "./api.js";
import { logout, requireLogin, session } from "./auth.js";
import { $, h, icon, mount } from "./dom.js";
import { connect } from "./ws.js";

const NAV = [
  ["Operations", [
    ["/", "Dashboard", "dashboard"],
    ["/pages/incidents.html", "Incidents", "incidents"],
    ["/pages/approvals.html", "Approvals", "approvals"],
    ["/pages/monitoring.html", "Monitoring", "monitoring"],
  ]],
  ["Intelligence", [
    ["/pages/agents.html", "Agent Control", "agents"],
    ["/pages/simulation.html", "Simulation Lab", "simulation"],
    ["/pages/knowledge.html", "Knowledge Base", "knowledge"],
  ]],
  ["Insights", [
    ["/pages/reports.html", "Reports", "reports"],
    ["/pages/analytics.html", "Analytics", "analytics"],
  ]],
];

const listeners = new Set();
let connStatus = "connecting";

export function onLiveEvent(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function currentPath() {
  const p = window.location.pathname;
  return p === "/index.html" ? "/" : p;
}

function sidebar() {
  const path = currentPath();
  const nav = h("nav", { class: "nav", "aria-label": "Main" },
    NAV.map(([section, items]) => [
      h("div", { class: "nav-section" }, section),
      items.map(([href, text, ic]) =>
        h("a", { href, class: path === href || (href !== "/" && path.startsWith(href.replace(".html", ""))) ? "active" : "",
          id: `nav-${ic}` }, icon(ic), h("span", {}, text))),
    ]));
  return [
    h("div", { class: "brand" },
      h("div", { class: "brand-logo" }, "S"),
      h("div", {}, h("div", { class: "brand-name" }, "AIOps Sentinel"), h("div", { class: "brand-sub" }, "Autonomous IT Operations"))),
    nav,
    h("div", { class: "sidebar-foot" },
      h("div", { id: "mode-line" }, "Telemetry: ..."),
      h("div", {}, h("a", { href: "/docs", target: "_blank", rel: "noopener" }, "API docs"))),
  ];
}

function topbar(title, crumb) {
  const user = session();
  const initials = (user?.full_name || user?.email || "?").split(/\s+/).map((p) => p[0]).join("").slice(0, 2).toUpperCase();
  return [
    h("button", { class: "btn ghost menu-toggle", "aria-label": "Open menu", onclick: () => document.body.classList.toggle("nav-open") }, icon("menu")),
    h("div", {}, h("div", { class: "page-title" }, title), crumb ? h("div", { class: "crumb" }, crumb) : null),
    h("div", { class: "spacer" }),
    h("span", { class: "mode-chip hide-sm", id: "mode-chip" }, "..."),
    h("div", { class: "conn", id: "conn" }, h("span", { class: "dot pulse" }), "Connecting"),
    h("div", { class: "user-menu" },
      h("div", { class: "avatar", title: user?.email || "" }, initials),
      h("div", { class: "who hide-sm" }, h("div", {}, user?.full_name || user?.email), h("div", { class: "subtle" }, user?.role)),
      h("button", { class: "btn ghost sm", title: "Sign out", onclick: logout }, icon("logout"))),
  ];
}

function setConn(status) {
  connStatus = status;
  const el = $("#conn");
  if (!el) return;
  const map = { live: ["ok", "Live"], connecting: ["warn pulse", "Connecting"], offline: ["bad", "Offline"], error: ["bad", "Auth error"] };
  const [cls, text] = map[status] || map.offline;
  mount(el, h("span", { class: `dot ${cls}` }), text);
}

async function refreshBadges() {
  try {
    const pending = await api.get("/api/approvals", { status: "pending" });
    const link = $("#nav-approvals");
    link?.querySelector(".count")?.remove();
    if (pending.length && link) link.append(h("span", { class: "count" }, pending.length));
  } catch { /* badge is best-effort */ }
  try {
    const mode = await api.get("/api/monitoring/mode");
    const chip = $("#mode-chip");
    if (chip) chip.textContent = mode.mode === "live" ? "Live telemetry" : "Synthetic telemetry";
    const line = $("#mode-line");
    if (line) line.textContent = `Telemetry: ${mode.mode}`;
  } catch { /* ignore */ }
}

export function initPage({ title, crumb } = {}) {
  if (!requireLogin()) return false;
  document.body.classList.add("app");
  mount($("#sidebar"), sidebar());
  mount($("#topbar"), topbar(title || document.title, crumb));
  if (!$("#toasts")) document.body.append(h("div", { id: "toasts", "aria-live": "polite" }));
  connect("/ws/activity", {
    onStatus: setConn,
    onEvent: (event) => {
      if (["approval_requested", "approval_approved", "approval_rejected"].includes(event.event_type)) refreshBadges();
      listeners.forEach((fn) => fn(event));
    },
  });
  document.addEventListener("click", (e) => {
    if (document.body.classList.contains("nav-open") && !e.target.closest("#sidebar, .menu-toggle")) {
      document.body.classList.remove("nav-open");
    }
  });
  refreshBadges();
  setInterval(refreshBadges, 30000);
  return true;
}

export const connectionStatus = () => connStatus;
