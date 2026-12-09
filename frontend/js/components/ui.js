// Small reusable UI pieces: badges, meters, KPI tiles, toasts, modals, empty states.

import { $, h } from "../core/dom.js";
import { label } from "../core/format.js";

export function badge(value, text) {
  return h("span", { class: `badge ${value || ""}` }, text ?? label(value));
}

export function severity(sev) {
  return h("span", { class: `badge ${sev}` }, sev);
}

export function meter(value) {
  const v = Math.max(0, Math.min(1, value || 0));
  return h("div", { class: `meter ${v < 0.5 ? "low" : v >= 0.8 ? "high" : ""}`, title: `${Math.round(v * 100)}%` },
    h("span", { style: { width: `${v * 100}%` } }));
}

export function confidence(value) {
  if (value === null || value === undefined) return h("span", { class: "muted" }, "-");
  return h("div", { class: "row", style: { minWidth: "120px" } }, meter(value), h("span", { class: "mono" }, `${Math.round(value * 100)}%`));
}

export function kpi(labelText, value, { tone = "", foot = "" } = {}) {
  return h("div", { class: `card kpi ${tone}` },
    h("div", { class: "kpi-label" }, labelText),
    h("div", { class: "kpi-value" }, value),
    foot ? h("div", { class: "kpi-foot" }, foot) : null);
}

export function empty(text) {
  return h("div", { class: "empty" }, text);
}

export function card(title, body, actions = []) {
  return h("section", { class: "card" },
    title ? h("div", { class: "card-header" }, h("h2", {}, title), ...actions) : null,
    body);
}

export function toast(message, kind = "info", ms = 4500) {
  let host = $("#toasts");
  if (!host) { host = h("div", { id: "toasts" }); document.body.append(host); }
  const el = h("div", { class: `toast ${kind}`, role: "status" }, message);
  host.append(el);
  setTimeout(() => el.remove(), ms);
}

export function errorToast(err) {
  toast(err?.message || String(err), "error", 7000);
}

export function modal({ title, body, actions = [] }) {
  return new Promise((resolve) => {
    const close = (value) => { backdrop.remove(); document.removeEventListener("keydown", onKey); resolve(value); };
    const onKey = (e) => { if (e.key === "Escape") close(null); };
    const buttons = actions.map((a) => h("button", { class: `btn ${a.kind || ""}`, onclick: () => close(a.value ?? a.label) }, a.label));
    const backdrop = h("div", { class: "modal-backdrop", onclick: (e) => { if (e.target === backdrop) close(null); } },
      h("div", { class: "modal", role: "dialog", "aria-modal": "true" },
        h("h2", {}, title), body, h("div", { class: "modal-actions" }, buttons)));
    document.body.append(backdrop);
    document.addEventListener("keydown", onKey);
    backdrop.querySelector(".btn:last-child")?.focus();
  });
}

export function loading(rows = 3) {
  return h("div", { class: "stack-sm" }, Array.from({ length: rows }, () => h("div", { class: "skeleton" })));
}

export function healthDot(status) {
  const cls = { healthy: "ok", degraded: "warn", critical: "bad", down: "bad" }[status] || "";
  return h("span", { class: `dot ${cls}` });
}
