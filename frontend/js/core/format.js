// Formatting helpers for dates, durations, numbers and labels.

export function time(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
}

export function dateTime(iso) {
  if (!iso) return "-";
  return new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function ago(iso) {
  if (!iso) return "-";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export function duration(seconds) {
  if (seconds === null || seconds === undefined) return "-";
  const s = Math.abs(seconds);
  if (s < 60) return `${s.toFixed(0)}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${Math.round(s % 60)}s`;
  return `${Math.floor(s / 3600)}h ${Math.round((s % 3600) / 60)}m`;
}

export function pct(v, digits = 0) {
  return v === null || v === undefined ? "-" : `${(v * 100).toFixed(digits)}%`;
}

export function num(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  return Number(v).toLocaleString(undefined, { maximumFractionDigits: digits });
}

export function label(s) {
  if (!s) return "-";
  return String(s).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
}

export const METRIC_LABELS = {
  error_rate_pct: ["Error rate", "%"],
  latency_p95_ms: ["p95 latency", "ms"],
  request_rate_rps: ["Requests", "rps"],
  cpu_pct: ["CPU", "%"],
  memory_pct: ["Memory", "%"],
  disk_pct: ["Disk", "%"],
  db_pool_used_pct: ["DB pool", "%"],
  availability: ["Availability", ""],
};

export function metric(name, value) {
  const [, unit] = METRIC_LABELS[name] || ["", ""];
  if (name === "availability") return value >= 1 ? "up" : "down";
  return `${num(value, value < 10 ? 1 : 0)}${unit ? " " + unit : ""}`;
}

export const AGENT_LABELS = {
  monitoring: "Monitoring", anomaly_detection: "Anomaly Detection", log_analysis: "Log Analysis",
  rag_knowledge: "RAG Knowledge", root_cause: "Root Cause", remediation: "Remediation",
  reporting: "Reporting", predictive_analysis: "Predictive", diagnostics: "Diagnostics",
  human: "Engineer", verification: "Verification",
};
export const agentLabel = (a) => AGENT_LABELS[a] || label(a || "system");
