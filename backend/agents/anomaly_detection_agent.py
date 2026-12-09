"""Agent 7: Anomaly Detection.

Statistical detection over the last 60 minutes of each metric:
* rolling z-score: recent window vs. a baseline window that excludes it,
* EWMA deviation: catches shifts the z-score window smooths over,
* linear trend: steady growth (memory leaks, filling disks),
* Isolation Forest across all metrics of a service (multivariate outliers).

Numbers are computed in Python. The LLM only explains the result in plain language.
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest
from backend.models.enums import EvidenceKind
from backend.schemas.agent_schema import Anomaly, AnomalyOutput, Evidence

METRICS = ("error_rate_pct", "latency_p95_ms", "request_rate_rps", "cpu_pct", "memory_pct", "disk_pct",
           "db_pool_used_pct")
MIN_STD = {"error_rate_pct": 0.5, "cpu_pct": 1.5, "memory_pct": 0.8, "disk_pct": 0.5, "db_pool_used_pct": 2.0}
Z_THRESHOLD = 4.0
EWMA_THRESHOLD = 3.0
RECENT_POINTS = 5  # 75 s at a 15 s step
BASELINE_GAP_MIN = 20  # baseline ends 20 min before now, so slow ramps are still visible


class AnomalyInput(BaseModel):
    services: list[str]
    window_minutes: int = Field(default=60, ge=15, le=360)


class AnomalyDetectionAgent(BaseAgent[AnomalyInput, AnomalyOutput]):
    name = "anomaly_detection"
    display_name = "Anomaly Detection Agent"
    responsibility = "Finds statistically unusual metric behaviour with z-scores, EWMA, trends and Isolation Forest."

    async def run(self, ctx: AgentContext, inp: AnomalyInput) -> AnomalyOutput:
        src = ctx.telemetry.metrics
        end = src.now()
        start = end - timedelta(minutes=inp.window_minutes)
        anomalies: list[Anomaly] = []
        evidence: list[Evidence] = []

        for service in inp.services:
            matrix: list[np.ndarray] = []
            for metric in METRICS:
                points = await src.series(service, metric, start, end)
                values = np.array([p.value for p in points], dtype=float)
                if len(values) < 30:
                    continue
                matrix.append(values)
                found = self._univariate(service, metric, values, points[-1].ts)
                for a in found:
                    anomalies.append(a)
                    evidence.append(self._to_evidence(ctx, a))
            iso = self._isolation_forest(service, matrix, end)
            if iso is not None:
                anomalies.append(iso)
                evidence.append(self._to_evidence(ctx, iso))

        anomalies.sort(key=lambda a: -a.score)
        fallback = self._template_explanation(anomalies)
        explanation = fallback
        if anomalies:
            listing = "\n".join(
                f"- {a.service} {a.metric}: {a.value:g} vs baseline {a.baseline:g} ({a.method}, score {a.score:.1f})"
                for a in anomalies[:8]
            )
            response = await ctx.llm.generate(LLMRequest(
                agent_name=self.name, task="explain_anomalies", incident_id=ctx.incident_id,
                system="You are an SRE explaining metric anomalies. Be factual and brief (max 3 sentences). "
                       "Do not guess root causes.",
                prompt=f"Explain these statistically detected anomalies:\n{listing}",
                fallback=fallback, max_output_tokens=250,
            ))
            explanation = response.text.strip() or fallback
        confidence = 0.0 if not anomalies else min(1.0, 0.5 + 0.1 * len({a.metric for a in anomalies}))
        return AnomalyOutput(anomalies=anomalies, explanation=explanation, evidence=evidence,
                             confidence=round(confidence, 2))

    # ------------------------------------------------------------------ detectors
    def _univariate(self, service: str, metric: str, values: np.ndarray, ts) -> list[Anomaly]:  # type: ignore[no-untyped-def]
        out: list[Anomaly] = []
        gap = BASELINE_GAP_MIN * 4  # points
        baseline = values[: max(len(values) - gap, 20)]
        recent = values[-RECENT_POINTS:]
        mean = float(np.mean(baseline))
        std = max(float(np.std(baseline)), MIN_STD.get(metric, 0.05 * max(abs(mean), 1.0)))
        current = float(np.mean(recent))
        z = (current - mean) / std

        if abs(z) >= Z_THRESHOLD:
            out.append(Anomaly(service=service, metric=metric, value=round(current, 2), baseline=round(mean, 2),
                               score=round(abs(z), 2), method="zscore", direction="up" if z > 0 else "down",
                               ts=ts, detail=f"recent mean is {abs(z):.1f} standard deviations from baseline"))
        else:
            ewma = self._ewma(values, alpha=0.3)
            dev = (ewma - mean) / std
            if abs(dev) >= EWMA_THRESHOLD:
                out.append(Anomaly(service=service, metric=metric, value=round(ewma, 2), baseline=round(mean, 2),
                                   score=round(abs(dev), 2), method="ewma", direction="up" if dev > 0 else "down",
                                   ts=ts, detail="exponentially weighted average drifted from baseline"))

        # Steady growth over the last 20 minutes (only for resources that can run out).
        if metric in {"memory_pct", "disk_pct"}:
            window = values[-80:]
            x = np.arange(len(window), dtype=float)
            slope, intercept = np.polyfit(x, window, 1)
            fitted = slope * x + intercept
            ss_res = float(np.sum((window - fitted) ** 2))
            ss_tot = float(np.sum((window - np.mean(window)) ** 2)) or 1e-9
            r2 = 1 - ss_res / ss_tot
            rise = float(slope * (len(window) - 1))
            if r2 >= 0.85 and rise >= max(8.0, 4 * std):
                per_min = slope * 4
                out.append(Anomaly(service=service, metric=metric, value=round(float(window[-1]), 2),
                                   baseline=round(float(window[0]), 2), score=round(r2 * 10, 2), method="trend",
                                   direction="up", ts=ts,
                                   detail=f"steady increase of {per_min:.2f} points/min over 20 min (R²={r2:.2f})"))
        return out

    @staticmethod
    def _ewma(values: np.ndarray, alpha: float) -> float:
        acc = float(values[0])
        for v in values[1:]:
            acc = alpha * float(v) + (1 - alpha) * acc
        return acc

    @staticmethod
    def _isolation_forest(service: str, matrix: list[np.ndarray], ts) -> Anomaly | None:  # type: ignore[no-untyped-def]
        if len(matrix) < 3:
            return None
        length = min(len(m) for m in matrix)
        if length < 50:
            return None
        from sklearn.ensemble import IsolationForest

        data = np.column_stack([m[-length:] for m in matrix])
        std = data.std(axis=0)
        std[std == 0] = 1.0
        scaled = (data - data.mean(axis=0)) / std
        model = IsolationForest(n_estimators=100, contamination=0.05, random_state=0)
        train = scaled[:-RECENT_POINTS]
        model.fit(train)
        flags = model.predict(scaled[-RECENT_POINTS:])
        share = float(np.mean(flags == -1))
        if share < 0.8:
            return None
        return Anomaly(service=service, metric="multivariate", value=share, baseline=0.05, score=round(share, 2),
                       method="isolation_forest", direction="up", ts=ts,
                       detail=f"{share:.0%} of the latest samples are multivariate outliers")

    # ------------------------------------------------------------------ evidence
    @staticmethod
    def _to_evidence(ctx: AgentContext, a: Anomaly) -> Evidence:
        signals: list[str] = []
        if a.method == "trend" and a.metric == "memory_pct":
            signals.append("memory_rising")
        elif a.method == "trend" and a.metric == "disk_pct":
            signals.append("disk_rising")
        elif a.metric == "request_rate_rps" and a.direction == "down":
            signals.append("traffic_drop")
        elif a.metric == "request_rate_rps" and a.direction == "up":
            signals.append("traffic_spike")
        return Evidence(
            kind=EvidenceKind.ANOMALY, produced_by="anomaly_detection", service=a.service,
            source_ref=ctx.telemetry.metrics.describe_query(a.service, a.metric) + f" [{a.method}]",
            content=f"{a.service} {a.metric}: {a.detail} (now {a.value:g}, baseline {a.baseline:g})",
            signals=signals, data=a.model_dump(mode="json"), weight=1.0 if signals else 0.6,
        )

    @staticmethod
    def _template_explanation(anomalies: list[Anomaly]) -> str:
        if not anomalies:
            return "No statistically significant anomalies in the last hour."
        parts = []
        for a in anomalies[:4]:
            parts.append(f"{a.service} {a.metric.replace('_', ' ')} {('rose' if a.direction == 'up' else 'fell')} "
                         f"to {a.value:g} from a baseline of {a.baseline:g} ({a.method})")
        return "Detected " + "; ".join(parts) + "."

    def summarize(self, out: AnomalyOutput) -> tuple[str, float | None, list[str]]:
        if not out.anomalies:
            return "No anomalies detected", out.confidence, []
        top = out.anomalies[0]
        return (f"{len(out.anomalies)} anomalies; strongest: {top.service} {top.metric} ({top.method})",
                out.confidence, [e.key for e in out.evidence])
