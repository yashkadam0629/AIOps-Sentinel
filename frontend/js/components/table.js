// Data table with client-side or server-side sorting and row click handling.

import { clear, h } from "../core/dom.js";
import { empty } from "./ui.js";

/**
 * columns: [{ key, label, render?(row), sortable?, class? }]
 * options: { onRowClick?(row), sort?: {key, order}, onSort?(key, order) (server-side), emptyText }
 */
export function dataTable(columns, rows, options = {}) {
  const state = { sort: options.sort || null };
  const wrap = h("div", { class: "table-wrap" });

  const render = () => {
    let data = [...rows];
    if (state.sort && !options.onSort) {
      const { key, order } = state.sort;
      data.sort((a, b) => {
        const x = a[key], y = b[key];
        if (x === y) return 0;
        if (x === null || x === undefined) return 1;
        if (y === null || y === undefined) return -1;
        return (x > y ? 1 : -1) * (order === "asc" ? 1 : -1);
      });
    }
    const head = h("tr", {}, columns.map((col) => {
      const active = state.sort?.key === col.key;
      return h("th", {
        class: col.sortable ? "sortable" : "",
        onclick: col.sortable ? () => {
          const order = active && state.sort.order === "desc" ? "asc" : "desc";
          state.sort = { key: col.key, order };
          if (options.onSort) options.onSort(col.key, order); else render();
        } : null,
      }, col.label, active ? h("span", { class: "arrow" }, state.sort.order === "asc" ? "▲" : "▼") : null);
    }));
    const body = data.length
      ? data.map((row) => h("tr", { class: options.onRowClick ? "clickable" : "", onclick: options.onRowClick ? () => options.onRowClick(row) : null },
          columns.map((col) => h("td", { class: col.class || "" }, col.render ? col.render(row) : (row[col.key] ?? "-")))))
      : [h("tr", {}, h("td", { colspan: columns.length }, empty(options.emptyText || "Nothing to show")))];
    clear(wrap).append(h("table", { class: "table" }, h("thead", {}, head), h("tbody", {}, body)));
  };
  render();
  return wrap;
}
