// Service dependency map drawn as SVG (layered layout, no library).

const NS = "http://www.w3.org/2000/svg";
const svgEl = (tag, attrs = {}) => {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  return el;
};

/**
 * graph: { nodes: [{id,label,tier}], edges: [{from,to,kind}] }
 * status: { [id]: "healthy" | "degraded" | "critical" | "down" | "unknown" }
 * impacted: Set of ids to highlight as affected
 */
export function dependencyGraph(graph, status = {}, impacted = new Set()) {
  // Layer = longest path from a root (services nobody depends on).
  const incoming = new Map(graph.nodes.map((n) => [n.id, 0]));
  graph.edges.forEach((e) => incoming.set(e.to, (incoming.get(e.to) || 0) + 1));
  const layer = new Map();
  const visit = (id, depth) => {
    if ((layer.get(id) ?? -1) >= depth) return;
    layer.set(id, depth);
    graph.edges.filter((e) => e.from === id).forEach((e) => visit(e.to, depth + 1));
  };
  graph.nodes.filter((n) => !incoming.get(n.id)).forEach((n) => visit(n.id, 0));
  graph.nodes.forEach((n) => { if (!layer.has(n.id)) layer.set(n.id, 0); });

  const columns = [];
  graph.nodes.forEach((n) => { (columns[layer.get(n.id)] ||= []).push(n); });
  const W = 170, H = 46, GX = 60, GY = 22;
  const maxRows = Math.max(...columns.map((c) => c.length));
  const width = columns.length * W + (columns.length - 1) * GX + 20;
  const height = maxRows * H + (maxRows - 1) * GY + 20;
  const pos = new Map();
  columns.forEach((col, ci) => {
    const offset = (height - (col.length * H + (col.length - 1) * GY)) / 2;
    col.forEach((n, ri) => pos.set(n.id, { x: 10 + ci * (W + GX), y: offset + ri * (H + GY) }));
  });

  const svg = svgEl("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "Service dependency map" });
  const defs = svgEl("defs");
  const marker = svgEl("marker", { id: "arrow", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "6", markerHeight: "6", orient: "auto" });
  marker.append(svgEl("path", { d: "M0 0L10 5L0 10z", fill: "#34405c" }));
  defs.append(marker);
  svg.append(defs);
  graph.edges.forEach((e) => {
    const a = pos.get(e.from), b = pos.get(e.to);
    if (!a || !b) return;
    const x1 = a.x + W, y1 = a.y + H / 2, x2 = b.x, y2 = b.y + H / 2, mx = (x1 + x2) / 2;
    svg.append(svgEl("path", { class: "edge", d: `M${x1} ${y1}C${mx} ${y1} ${mx} ${y2} ${x2} ${y2}`, "marker-end": "url(#arrow)",
      "stroke-dasharray": e.kind === "external" ? "4 4" : "" }));
  });
  graph.nodes.forEach((n) => {
    const p = pos.get(n.id);
    const g = svgEl("g", { class: `node ${status[n.id] || "unknown"} ${impacted.has(n.id) ? "impacted" : ""}`, transform: `translate(${p.x},${p.y})` });
    g.append(svgEl("rect", { width: W, height: H, rx: 8 }));
    const name = svgEl("text", { x: 12, y: 20 });
    name.textContent = n.label.length > 22 ? `${n.label.slice(0, 21)}…` : n.label;
    const sub = svgEl("text", { x: 12, y: 36, class: "sub" });
    sub.textContent = `${n.id} · tier ${n.tier}`;
    const tip = svgEl("title");
    tip.textContent = `${n.label} (${n.id}), tier ${n.tier}${status[n.id] ? ", " + status[n.id] : ""}`;
    g.append(tip);
    g.append(name, sub);
    svg.append(g);
  });
  const wrap = document.createElement("div");
  wrap.className = "dep-graph";
  wrap.append(svg);
  return wrap;
}
