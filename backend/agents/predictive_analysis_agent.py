"""Agent 8: Predictive Failure Analysis.

Fits a least-squares trend to recent history of resources that can run out
(memory, disk, CPU, DB pool) and estimates when each would cross its limit, with
an 80% interval from the slope's standard error. Results are *risk estimates*:
the output says so explicitly and never claims a failure will happen.
"""

from __future__ import annotations

from datetime import timedelta

import numpy as np
from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest
from backend.models.enums import RiskLevel
from backend.schemas.agent_schema import PredictiveOutput, RiskForecast
from backend.simulation.topology import MONITORED_SERVICES

LIMITS = {"memory_pct": 95.0, "disk_pct": 95.0, "cpu_pct": 95.0, "db_pool_used_pct": 100.0}
RECOMMENDATIONS = {
    "memory_pct": "Investigate memory growth (heap profile) and schedule a controlled restart before the limit.",
    "disk_pct": "Rotate or archive logs and expand the volume before it fills.",
    "cpu_pct": "Review background jobs and consider adding replicas.",
    "db_pool_used_pct": "Check for connection leaks and long transactions; review pool sizing.",
}
Z80 = 1.2816


class PredictiveInput(BaseModel):
    services: list[str] = Field(default_factory=lambda: list(MONITORED_SERVICES))
    history_minutes: int = Field(default=120, ge=30, le=24 * 60)
    min_r2: float = 0.6


class PredictiveAnalysisAgent(BaseAgent[PredictiveInput, PredictiveOutput]):
    name = "predictive_analysis"
    display_name = "Predictive Failure Analysis Agent"
    responsibility = "Projects resource trends to estimate exhaustion risk before it becomes an incident."
    timeout_seconds = 90

    async def run(self, ctx: AgentContext, inp: PredictiveInput) -> PredictiveOutput:
        src = ctx.telemetry.metrics
        now = src.now()
        start = now - timedelta(minutes=inp.history_minutes)
        forecasts: list[RiskForecast] = []
        for service in inp.services:
            for metric, limit in LIMITS.items():
                points = await src.series(service, metric, start, now)
                if len(points) < 40:
                    continue
                forecast = self._forecast(service, metric, limit, points, now, inp.min_r2)
                if forecast is not None:
                    forecasts.append(forecast)

        order = {RiskLevel.CRITICAL: 0, RiskLevel.HIGH: 1, RiskLevel.MEDIUM: 2, RiskLevel.LOW: 3}
        forecasts.sort(key=lambda f: (order[f.risk_level], f.eta_low or now + timedelta(days=999)))
        attention = sorted({f.service for f in forecasts if f.risk_level in {RiskLevel.CRITICAL, RiskLevel.HIGH}})
        fallback = (
            "No resource is trending towards its limit." if not forecasts else
            "; ".join(f"{f.service} {f.metric} {f.risk_level.value} risk"
                      + (f", limit possibly reached in {self._fmt_eta(f, now)}" if f.eta_low else "")
                      for f in forecasts[:4]) + ". These are estimates from recent trends, not certainties."
        )
        summary = fallback
        if forecasts:
            response = await ctx.llm.generate(LLMRequest(
                agent_name=self.name, task="risk_summary", incident_id=ctx.incident_id,
                system="Summarise resource risk estimates in 2 sentences. Always present them as estimates, "
                       "never as certain failures.",
                prompt=fallback, fallback=fallback, max_output_tokens=200,
            ))
            summary = response.text.strip() or fallback
        return PredictiveOutput(forecasts=forecasts, services_needing_attention=attention, summary=summary)

    @staticmethod
    def _forecast(service: str, metric: str, limit: float, points, now, min_r2: float) -> RiskForecast | None:  # type: ignore[no-untyped-def]
        t0 = points[0].ts
        x = np.array([(p.ts - t0).total_seconds() / 3600 for p in points])  # hours
        y = np.array([p.value for p in points])
        if np.ptp(x) == 0:
            return None
        slope, intercept = np.polyfit(x, y, 1)
        fitted = slope * x + intercept
        residuals = y - fitted
        ss_tot = float(np.sum((y - y.mean()) ** 2)) or 1e-9
        r2 = 1 - float(np.sum(residuals ** 2)) / ss_tot
        current = float(np.mean(y[-4:]))

        if slope <= 0 or r2 < min_r2:
            if current >= 0.9 * limit:
                return RiskForecast(service=service, metric=metric, risk_level=RiskLevel.HIGH,
                                    current_value=round(current, 2), threshold=limit, slope_per_hour=round(slope, 3),
                                    method="level_check", recommendation=RECOMMENDATIONS[metric],
                                    note="Already near the limit, without a clear upward trend. "
                                         "Estimate, not a prediction of certain failure.")
            return None

        n = len(x)
        se = float(np.sqrt(np.sum(residuals ** 2) / max(n - 2, 1)) / np.sqrt(np.sum((x - x.mean()) ** 2)))
        remaining = max(limit - current, 0.0)
        slope_hi = slope + Z80 * se
        slope_lo = max(slope - Z80 * se, 1e-6)
        eta_low = now + timedelta(hours=remaining / slope_hi)
        eta_high = now + timedelta(hours=min(remaining / slope_lo, 24 * 30))
        hours = remaining / slope
        if hours <= 1:
            level = RiskLevel.CRITICAL
        elif hours <= 6:
            level = RiskLevel.HIGH
        elif hours <= 24:
            level = RiskLevel.MEDIUM
        else:
            if current < 0.8 * limit:
                return None
            level = RiskLevel.LOW
        return RiskForecast(service=service, metric=metric, risk_level=level, current_value=round(current, 2),
                            threshold=limit, slope_per_hour=round(slope, 3), eta_low=eta_low, eta_high=eta_high,
                            method=f"linear_trend (R²={r2:.2f}, n={n})", recommendation=RECOMMENDATIONS[metric])

    @staticmethod
    def _fmt_eta(f: RiskForecast, now) -> str:  # type: ignore[no-untyped-def]
        def fmt(td: timedelta) -> str:
            minutes = max(int(td.total_seconds() // 60), 0)
            return f"{minutes} min" if minutes < 120 else f"{minutes / 60:.1f} h"
        assert f.eta_low and f.eta_high
        return f"{fmt(f.eta_low - now)}-{fmt(f.eta_high - now)}"

    def summarize(self, out: PredictiveOutput) -> tuple[str, float | None, list[str]]:
        if not out.forecasts:
            return "No exhaustion risks found", None, []
        return (f"{len(out.forecasts)} risk(s); attention needed: {', '.join(out.services_needing_attention) or 'none'}",
                None, [])
