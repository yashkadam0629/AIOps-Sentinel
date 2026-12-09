// Chart.js wrappers using the dark theme. Chart.js is loaded locally from
// /assets/vendor (no CDN needed). One chart instance per canvas is kept and updated.

const Chart = window.Chart;
const palette = ["#22d3ee", "#a78bfa", "#f59e0b", "#34d399", "#f472b6", "#60a5fa", "#fb7185", "#facc15"];
const charts = new WeakMap();

if (Chart) {
  Chart.defaults.color = "#a3adc2";
  Chart.defaults.borderColor = "rgba(38, 48, 73, 0.8)";
  Chart.defaults.font.family = "Inter, Segoe UI, system-ui, sans-serif";
  Chart.defaults.font.size = 11;
  Chart.defaults.plugins.legend.labels.boxWidth = 10;
  Chart.defaults.plugins.legend.labels.boxHeight = 10;
  Chart.defaults.animation.duration = 250;
}

export const color = (i) => palette[i % palette.length];

function render(canvas, config) {
  if (!Chart) return null;
  const existing = charts.get(canvas);
  if (existing) {
    existing.data = config.data;
    existing.options = config.options;
    existing.update("none");
    return existing;
  }
  const chart = new Chart(canvas, config);
  charts.set(canvas, chart);
  return chart;
}

const timeLabel = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** series: [{ name, points: [[iso, value], ...] }] */
export function lineChart(canvas, series, { unit = "", yMax, thresholds = [], fill = false } = {}) {
  const longest = series.reduce((a, s) => (s.points.length > a.length ? s.points : a), []);
  const labels = longest.map(([ts]) => timeLabel(ts));
  const datasets = series.map((s, i) => ({
    label: s.name, data: s.points.map(([, v]) => v), borderColor: s.color || color(i),
    backgroundColor: (s.color || color(i)) + "22", borderWidth: 1.6, pointRadius: 0, tension: 0.25, fill,
  }));
  thresholds.forEach((t) => datasets.push({
    label: t.label, data: labels.map(() => t.value), borderColor: t.color || "#f43f5e", borderDash: [4, 4],
    borderWidth: 1, pointRadius: 0, fill: false,
  }));
  return render(canvas, {
    type: "line",
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      scales: {
        x: { ticks: { maxTicksLimit: 8 }, grid: { display: false } },
        y: { beginAtZero: true, suggestedMax: yMax, ticks: { callback: (v) => `${v}${unit}` } },
      },
      plugins: { legend: { display: datasets.length > 1, position: "bottom" },
        tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${Number(c.parsed.y).toFixed(1)}${unit}` } } },
    },
  });
}

export function barChart(canvas, labels, datasets, { stacked = false, horizontal = false, unit = "" } = {}) {
  return render(canvas, {
    type: "bar",
    data: { labels, datasets: datasets.map((d, i) => ({ backgroundColor: d.color || color(i), borderRadius: 4, maxBarThickness: 28, ...d })) },
    options: {
      responsive: true, maintainAspectRatio: false, indexAxis: horizontal ? "y" : "x",
      scales: { x: { stacked, grid: { display: horizontal } }, y: { stacked, beginAtZero: true, grid: { display: !horizontal },
        ticks: { callback: (v, i, ticks) => (horizontal ? labelsShort(labels[i]) : `${v}${unit}`) } } },
      plugins: { legend: { display: datasets.length > 1, position: "bottom" } },
    },
  });
}

function labelsShort(text) {
  return text && text.length > 28 ? `${text.slice(0, 27)}…` : text;
}

export function doughnut(canvas, labels, values, colors) {
  return render(canvas, {
    type: "doughnut",
    data: { labels, datasets: [{ data: values, backgroundColor: colors || labels.map((_, i) => color(i)), borderWidth: 0 }] },
    options: { responsive: true, maintainAspectRatio: false, cutout: "68%", plugins: { legend: { position: "right" } } },
  });
}
