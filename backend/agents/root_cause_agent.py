"""Agent 4: Root Cause Analysis.

Scores every hypothesis in the cause catalogue against the evidence collected by
the other agents:

    support      = sum(signature weight x evidence weight) for matching signals
    contradiction = same, for signals that argue against the cause
    confidence   = 1 - exp(-(support - contradiction) / 1.6)

Then three guards apply:
* capped at 0.60 unless the support comes from at least two kinds of evidence
  (for example metric + log),
* capped at 0.30 when only generic symptoms (errors, latency) support it,
* historical incidents add at most +0.15, and only on top of current evidence.

The LLM writes the investigation narrative. It never sets the confidence, the
ranking or the cited evidence.
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import timedelta

from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest
from backend.models.enums import EvidenceKind
from backend.schemas.agent_schema import (
    Evidence,
    Hypothesis,
    IncidentAlert,
    KnowledgeHit,
    RootCauseNarrative,
    RootCauseOutput,
)
from backend.services.cause_catalog import CAUSES, GENERIC_SIGNALS, NON_SPECIFIC_SIGNALS, CauseDefinition

CONFIDENCE_THRESHOLD = 0.65
MIN_LEAD = 0.10
HISTORICAL_BONUS_MAX = 0.15
# Contradicting signals that only count when observed on the cause's own service.
LOCAL_SIGNALS = {"pool_normal", "pool_saturated", "db_connectivity_ok", "cpu_high", "upstream_slow",
                 "recent_deployment", "no_recent_deployment", "config_error"}


class RootCauseInput(BaseModel):
    alert: IncidentAlert
    evidence: list[Evidence]
    knowledge: list[KnowledgeHit] = Field(default_factory=list)
    excluded_causes: list[str] = Field(default_factory=list)  # remediation already failed for these
    round: int = 1


class RootCauseAgent(BaseAgent[RootCauseInput, RootCauseOutput]):
    name = "root_cause"
    display_name = "Root Cause Analysis Agent"
    responsibility = "Correlates metrics, logs and history, ranks causes and explains the evidence for each."

    async def run(self, ctx: AgentContext, inp: RootCauseInput) -> RootCauseOutput:
        new_evidence = await self._deployment_evidence(ctx, inp)
        evidence = list(inp.evidence) + new_evidence
        current = [e for e in evidence if e.is_current]
        by_signal: dict[str, list[Evidence]] = defaultdict(list)
        for e in current:
            for s in e.signals:
                by_signal[s].append(e)

        ranked = [self._score(cause, by_signal, inp) for cause in CAUSES.values()]
        ranked.sort(key=lambda h: (-h.confidence, -h.score))
        primary = ranked[0]
        runner_up = ranked[1] if len(ranked) > 1 else None
        lead = primary.confidence - (runner_up.confidence if runner_up else 0.0)
        sufficient = primary.confidence >= CONFIDENCE_THRESHOLD and lead >= MIN_LEAD

        missing: list[str] = []
        diagnostics: list[str] = []
        if not sufficient:
            if primary.confidence < CONFIDENCE_THRESHOLD:
                missing.append(f"Confidence {primary.confidence:.2f} is below {CONFIDENCE_THRESHOLD}")
            if runner_up and lead < MIN_LEAD:
                missing.append(f"Cannot separate '{primary.label}' from '{runner_up.label}' "
                               f"(lead {lead:.2f})")
            for h in ranked[:2]:
                for d in CAUSES[h.cause].diagnostics:
                    if d not in diagnostics:
                        diagnostics.append(d)

        target = self._target_service(primary.cause, by_signal, inp.alert)
        cause_def = CAUSES[primary.cause]
        recommended = [self._describe_action(a, target, p) for a, _, p in cause_def.remediations]

        fallback = RootCauseNarrative(investigation_summary=self._template_summary(inp.alert, primary, ranked,
                                                                                   evidence, sufficient))
        narrative = await self._narrative(ctx, inp, primary, ranked[:3], evidence, fallback)
        for h in ranked:
            if h.cause in narrative.reasoning_per_cause:
                h.reasoning = narrative.reasoning_per_cause[h.cause][:600] or h.reasoning

        return RootCauseOutput(
            primary_cause=primary.label,
            primary_cause_id=primary.cause,
            alternative_causes=[h for h in ranked[1:4] if h.confidence > 0],
            confidence=primary.confidence,
            supporting_evidence=primary.supporting,
            contradicting_evidence=primary.contradicting,
            recommended_actions=recommended,
            missing_information=missing,
            diagnostic_requests=diagnostics,
            investigation_summary=narrative.investigation_summary,
            sufficient_evidence=sufficient,
            ranked=ranked,
            target_service=target,
            new_evidence=new_evidence,
        )

    # ------------------------------------------------------------------ scoring
    def _score(self, cause: CauseDefinition, by_signal: dict[str, list[Evidence]],
               inp: RootCauseInput) -> Hypothesis:
        support = 0.0
        supporting: list[Evidence] = []
        specific = False
        for signal, weight in cause.supports.items():
            items = by_signal.get(signal)
            if not items:
                continue
            best = max(items, key=lambda e: e.weight)
            support += weight * best.weight
            supporting.extend(items)
            if signal not in NON_SPECIFIC_SIGNALS:
                specific = True

        locus = self._locus(cause, by_signal)
        contra = 0.0
        contradicting: list[Evidence] = []
        for signal, weight in cause.contradicts.items():
            items = [e for e in by_signal.get(signal, [])
                     if signal not in LOCAL_SIGNALS or locus is None or e.service == locus]
            if not items:
                continue
            best = max(items, key=lambda e: e.weight)
            contra += weight * best.weight
            contradicting.extend(items)

        net = support - contra
        confidence = 1 - math.exp(-net / 1.6) if net > 0 else 0.0
        kinds = {e.kind for e in supporting}
        if len(kinds) < 2:
            confidence = min(confidence, 0.60)
        if not specific:
            confidence = min(confidence, 0.30)

        historical: list[str] = []
        if specific and net > 0:
            matches = [h for h in inp.knowledge if h.source_type == "incident" and h.root_cause == cause.id]
            if matches:
                best_hist = max(matches, key=lambda h: h.similarity)
                confidence += HISTORICAL_BONUS_MAX * min(1.0, best_hist.similarity)
                historical = [h.ref_id for h in matches]

        reasoning_bits = [f"support {support:.2f} from {', '.join(sorted({s for e in supporting for s in e.signals if s in cause.supports}))}"
                          if supporting else "no supporting evidence"]
        if contradicting:
            reasoning_bits.append(
                f"contradicted ({contra:.2f}) by {', '.join(sorted({s for e in contradicting for s in e.signals if s in cause.contradicts}))}")
        if cause.id in inp.excluded_causes:
            confidence *= 0.3
            reasoning_bits.append("its remediation was already tried and the service did not recover")
        if historical:
            reasoning_bits.append(f"matches {len(historical)} past incident(s)")

        return Hypothesis(
            cause=cause.id, label=cause.label, score=round(net, 3), confidence=round(min(confidence, 0.97), 3),
            supporting=list(dict.fromkeys(e.key for e in supporting)),
            contradicting=list(dict.fromkeys(e.key for e in contradicting)),
            historical_support=historical, reasoning="; ".join(reasoning_bits),
        )

    @staticmethod
    def _locus(cause: CauseDefinition, by_signal: dict[str, list[Evidence]]) -> str | None:
        """Service where the cause's most specific supporting evidence was observed."""
        best: Evidence | None = None
        for signal, weight in sorted(cause.supports.items(), key=lambda kv: -kv[1]):
            if signal in NON_SPECIFIC_SIGNALS:
                continue
            for e in by_signal.get(signal, []):
                if best is None or e.weight > best.weight:
                    best = e
            if best is not None:
                return best.service
        return None

    def _target_service(self, cause_id: str, by_signal: dict[str, list[Evidence]], alert: IncidentAlert) -> str:
        if cause_id == "api_dependency_failure":
            for signal in ("upstream_slow", "dependency_latency_high"):
                for e in sorted(by_signal.get(signal, []), key=lambda e: -e.weight):
                    dep = e.data.get("dependency")
                    if dep:
                        return str(dep)
        if cause_id == "authentication_failure":
            for e in by_signal.get("auth_failure", []):
                if e.service and "auth" in e.service:
                    return e.service
        if cause_id == "database_down":
            return "shop-db"
        locus = self._locus(CAUSES[cause_id], by_signal)
        return locus or alert.service or "unknown"

    async def _deployment_evidence(self, ctx: AgentContext, inp: RootCauseInput) -> list[Evidence]:
        if any(e.produced_by == "root_cause" and ("recent_deployment" in e.signals or
                                                   "no_recent_deployment" in e.signals) for e in inp.evidence):
            return []  # already gathered in an earlier round
        alert = inp.alert
        since = alert.timestamp - timedelta(minutes=45)
        services = set(alert.affected_services) | ({alert.service} if alert.service else set())
        deployments = [d for d in await ctx.telemetry.deployments.recent(since) if d["service"] in services
                       and d["deployed_at"] <= alert.timestamp and d.get("status") != "rolled_back"]
        out: list[Evidence] = []
        if not deployments:
            out.append(Evidence(
                kind=EvidenceKind.DEPLOYMENT, produced_by="root_cause", service=alert.service,
                source_ref="deployments:last-45m",
                content=f"No deployments to {', '.join(sorted(services))} in the 45 minutes before detection",
                signals=["no_recent_deployment"], weight=1.0,
            ))
            return out
        log_versions = {(e.service, e.data.get("version")) for e in inp.evidence
                        if e.kind == EvidenceKind.LOG and e.data.get("version")}
        for d in deployments:
            minutes = (alert.timestamp - d["deployed_at"]).total_seconds() / 60
            out.append(Evidence(
                kind=EvidenceKind.DEPLOYMENT, produced_by="root_cause", service=d["service"],
                source_ref=f"deployments:{d['service']}:{d['version']}",
                content=f"{d['service']} {d['version']} (from {d.get('previous_version')}) was deployed "
                        f"{minutes:.0f} min before detection",
                signals=["recent_deployment"], data={"version": d["version"],
                                                     "previous_version": d.get("previous_version")},
                weight=1.0, observed_at=d["deployed_at"],
            ))
            if (d["service"], d["version"]) in log_versions:
                out.append(Evidence(
                    kind=EvidenceKind.LOG, produced_by="root_cause", service=d["service"],
                    source_ref=f"logs+deployments:{d['service']}:{d['version']}",
                    content=f"Error logs on {d['service']} reference the newly deployed build {d['version']}",
                    signals=["deploy_version_in_errors"], data={"version": d["version"]}, weight=1.2,
                ))
        return out

    # ------------------------------------------------------------------ narrative
    async def _narrative(self, ctx: AgentContext, inp: RootCauseInput, primary: Hypothesis,
                         top: list[Hypothesis], evidence: list[Evidence],
                         fallback: RootCauseNarrative) -> RootCauseNarrative:
        index = {e.key: e for e in evidence}
        lines = []
        for h in top:
            cited = [index[k].content for k in h.supporting[:4] if k in index]
            lines.append(f"* {h.cause} ({h.label}) confidence={h.confidence:.2f}; {h.reasoning}\n  evidence: "
                         + " | ".join(cited))
        historical = [f"* {k.source}: {k.root_cause} (similarity {k.similarity:.2f}) [HISTORICAL, not proof]"
                      for k in inp.knowledge if k.source_type == "incident"][:3]
        prompt = (
            f"Incident: {inp.alert.description}\n\nRanked hypotheses (scores are final, do not change them):\n"
            + "\n".join(lines)
            + ("\n\nSimilar past incidents:\n" + "\n".join(historical) if historical else "")
            + "\n\nWrite a concise investigation summary (3-5 sentences) for an on-call engineer: what was "
              "observed, why the top hypothesis is favoured, what argues against the alternatives. Only cite the "
              "evidence above. Treat past incidents as context, never as proof. Also give one sentence of "
              "reasoning per cause id."
        )
        response = await ctx.llm.generate(LLMRequest(
            agent_name=self.name, task="rca_narrative", incident_id=ctx.incident_id,
            system="You are a senior SRE. You explain evidence-based conclusions; you never invent evidence.",
            prompt=prompt, response_schema=RootCauseNarrative, fallback=fallback, max_output_tokens=700,
        ))
        return response.parsed or fallback

    @staticmethod
    def _template_summary(alert: IncidentAlert, primary: Hypothesis, ranked: list[Hypothesis],
                          evidence: list[Evidence], sufficient: bool) -> str:
        index = {e.key: e for e in evidence}
        cited = [index[k].content for k in primary.supporting if k in index and
                 any(s not in GENERIC_SIGNALS for s in index[k].signals)][:3]
        alternatives = [h for h in ranked[1:3] if h.confidence > 0]
        text = f"{alert.description} Most likely cause: {primary.label} (confidence {primary.confidence:.2f})."
        if cited:
            text += " Key evidence: " + "; ".join(cited) + "."
        if alternatives:
            text += " Alternatives considered: " + ", ".join(
                f"{h.label} ({h.confidence:.2f})" for h in alternatives) + "."
        if not sufficient:
            text += " Evidence is not yet sufficient to act; more diagnostics are needed."
        return text

    @staticmethod
    def _describe_action(action_id: str, target: str, params: dict[str, object]) -> str:
        script = params.get("script")
        target_name = target if action_id != "restart_container" or target else "service"
        return f"{action_id}({target_name}{', ' + str(script) if script else ''})"

    def summarize(self, out: RootCauseOutput) -> tuple[str, float | None, list[str]]:
        state = "sufficient evidence" if out.sufficient_evidence else "needs more evidence"
        return (f"{out.primary_cause} on {out.target_service} ({out.confidence:.2f}, {state})",
                out.confidence, out.supporting_evidence)
