"""Agent 2: Log Analysis.

1. Fetch logs for the incident window (WARNING and above).
2. Normalise each message into a template (numbers, ids, IPs, quoted values masked).
3. Cluster identical templates per level and count them.
4. Classify clusters with regular expressions (db pool, auth, timeout, ...).
5. Ask the LLM to interpret only the clusters no rule could classify.

Every finding cites real log line ids: nothing is invented.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from backend.agents.base_agent import AgentContext, BaseAgent
from backend.llm.base import LLMRequest, wrap_untrusted
from backend.models.enums import EvidenceKind
from backend.schemas.agent_schema import (
    Evidence,
    LogAnalysisOutput,
    LogCluster,
    LogInterpretationBatch,
    LogRecord,
)

# (category, pattern). The first match wins, so specific patterns come first.
CLASSIFIERS: list[tuple[str, re.Pattern[str]]] = [
    ("db_pool_timeout", re.compile(r"QueuePool limit|pool .*(exhausted|timed out)|checkout from pool waited", re.I)),
    ("db_unreachable", re.compile(r"OperationalError.*(no route to host|could not connect|connection refused)"
                                  r"|connection to server .* failed", re.I)),
    ("auth_failure", re.compile(r"JWT|signature verification|401 Unauthorized|token .*(invalid|expired|rejected)",
                                re.I)),
    ("upstream_slow", re.compile(r"Upstream [\w-]+ responded in", re.I)),
    ("third_party_timeout", re.compile(r"(ReadTimeout|did not respond).*(gateway|provider|third)"
                                       r"|payment-gateway did not respond", re.I)),
    ("out_of_memory", re.compile(r"MemoryError|OutOfMemory|heap usage|GC pause", re.I)),
    ("disk_full", re.compile(r"No space left on device|Disk usage at", re.I)),
    ("config_error", re.compile(r"ConfigError|missing required key|invalid configuration", re.I)),
    ("code_exception", re.compile(r"\b(AttributeError|TypeError|KeyError|NameError|ValueError|NullPointer\w*)\b")),
    ("cpu_starvation", re.compile(r"event loop blocked|heartbeat delayed", re.I)),
    ("cache_failure", re.compile(r"cache (unavailable|connection)", re.I)),
    ("timeout", re.compile(r"timed out|timeout after|Request timeout", re.I)),
    ("http_5xx", re.compile(r"\b5\d\d\b")),
]

CATEGORY_CAUSES = {
    "db_pool_timeout": "Database connection pool exhausted",
    "db_unreachable": "Database host unreachable from the application",
    "auth_failure": "Authentication / token validation failures",
    "upstream_slow": "A dependency is responding slowly",
    "third_party_timeout": "Third-party API not responding",
    "out_of_memory": "Memory pressure in the application",
    "disk_full": "Disk is full or nearly full",
    "config_error": "Invalid or missing configuration",
    "code_exception": "Application code exception",
    "cpu_starvation": "Workers starved of CPU",
    "cache_failure": "Cache unavailable",
    "timeout": "Requests timing out",
    "http_5xx": "Server errors returned to clients",
}

_MASKS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I), "<uuid>"),
    (re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b"), "<ip>"),
    (re.compile(r"\b(?:ord|usr|txn|req)_\w+\b"), "<id>"),
    (re.compile(r"\bv\d+\.\d+\.\d+\b"), "<version>"),
    (re.compile(r"\b0x[0-9a-f]+\b", re.I), "<hex>"),
    (re.compile(r"\d+(?:\.\d+)?"), "<n>"),
]
_UPSTREAM = re.compile(r"Upstream ([\w-]+) responded")
_VERSION = re.compile(r"\b(v\d+\.\d+\.\d+)\b")


def template_of(message: str) -> str:
    text = message
    for pattern, token in _MASKS:
        text = pattern.sub(token, text)
    return text


def classify(message: str) -> str:
    for category, pattern in CLASSIFIERS:
        if pattern.search(message):
            return category
    return "unclassified"


class LogAnalysisInput(BaseModel):
    services: list[str]
    start: datetime
    end: datetime
    min_level: str = "WARNING"
    max_clusters: int = Field(default=12, ge=1, le=50)


class LogAnalysisAgent(BaseAgent[LogAnalysisInput, LogAnalysisOutput]):
    name = "log_analysis"
    display_name = "Log Analysis Agent"
    responsibility = "Groups error logs into patterns, classifies them and cites the actual log lines."

    async def run(self, ctx: AgentContext, inp: LogAnalysisInput) -> LogAnalysisOutput:
        records = await ctx.telemetry.logs.fetch(inp.start, inp.end, inp.services)
        levels = {"WARNING": 1, "ERROR": 2, "CRITICAL": 3}
        floor = levels.get(inp.min_level, 1)
        relevant = [r for r in records if levels.get(r.level, 0) >= floor]

        clusters = self._cluster(relevant)
        clusters.sort(key=lambda c: (-levels.get(c.level, 0), -c.count))
        clusters = clusters[: inp.max_clusters]

        await self._interpret_unclassified(ctx, clusters)

        evidence: list[Evidence] = []
        for c in clusters:
            signals = [] if c.category == "unclassified" else [c.category]
            data: dict[str, object] = {"cluster_id": c.cluster_id, "count": c.count, "template": c.template}
            upstream = _UPSTREAM.search(c.sample_message)
            if upstream:
                data["dependency"] = upstream.group(1)
            version = _VERSION.search(c.sample_message)
            if version and c.level in {"ERROR", "CRITICAL"}:
                data["version"] = version.group(1)
            # Weight grows with how often the pattern occurred (1 line ~0.5, 30+ lines ~1.4).
            weight = min(1.5, 0.5 + 0.6 * math.log10(c.count + 1))
            evidence.append(Evidence(
                kind=EvidenceKind.LOG, produced_by="log_analysis", service=c.services[0],
                source_ref=",".join(c.sample_ids[:3]),
                content=f'{c.count}x {c.level} on {", ".join(c.services)}: "{c.sample_message[:220]}"',
                signals=signals, data=data, weight=round(weight, 2), observed_at=c.last_seen,
            ))

        errors = [c for c in clusters if c.level in {"ERROR", "CRITICAL"}]
        categories = [c.category for c in clusters if c.category != "unclassified"]
        possible = list(dict.fromkeys(CATEGORY_CAUSES[c] for c in categories if c in CATEGORY_CAUSES))
        total = sum(c.count for c in clusters) or 1
        classified = sum(c.count for c in clusters if c.category != "unclassified")
        confidence = 0.0 if not clusters else round(0.4 + 0.5 * classified / total, 2)

        summary = (
            f"Analysed {len(records)} log lines ({len(relevant)} at {inp.min_level}+); "
            f"{len(clusters)} patterns, {len(errors)} error patterns."
        )
        if clusters:
            top = clusters[0]
            summary += f' Most frequent: {top.count}x "{top.sample_message[:120]}".'

        return LogAnalysisOutput(
            identified_errors=[c.sample_message for c in errors][:8],
            error_patterns=clusters,
            affected_services=sorted({s for c in errors for s in c.services}),
            possible_causes=possible,
            evidence=evidence,
            confidence=confidence,
            lines_analyzed=len(records),
            summary=summary,
        )

    @staticmethod
    def _cluster(records: list[LogRecord]) -> list[LogCluster]:
        groups: dict[tuple[str, str], list[LogRecord]] = defaultdict(list)
        for r in records:
            groups[(r.level, template_of(r.message))].append(r)
        clusters: list[LogCluster] = []
        for (level, template), items in groups.items():
            items.sort(key=lambda r: r.ts)
            cid = "cl_" + hashlib.sha1(f"{level}|{template}".encode()).hexdigest()[:8]
            clusters.append(LogCluster(
                cluster_id=cid, template=template, category=classify(items[0].message), level=level,
                count=len(items), services=sorted({r.service for r in items}),
                first_seen=items[0].ts, last_seen=items[-1].ts,
                sample_ids=[r.id for r in items[:5]], sample_message=items[-1].message,
            ))
        return clusters

    async def _interpret_unclassified(self, ctx: AgentContext, clusters: list[LogCluster]) -> None:
        unknown = [c for c in clusters if c.category == "unclassified" and c.level in {"ERROR", "CRITICAL"}]
        if not unknown:
            return
        allowed = sorted(CATEGORY_CAUSES)
        listing = "\n".join(f"{c.cluster_id}: {c.count}x {c.template}" for c in unknown)
        response = await ctx.llm.generate(LLMRequest(
            agent_name=self.name, task="interpret_log_clusters", incident_id=ctx.incident_id,
            system="You classify application error log patterns. Use only the categories given. "
                   "If unsure, answer 'unclassified'.",
            prompt=f"Categories: {', '.join(allowed)}, unclassified.\nClassify each cluster:\n"
                   + wrap_untrusted("logs", listing),
            response_schema=LogInterpretationBatch,
            fallback=LogInterpretationBatch(items=[]),
            max_output_tokens=400,
        ))
        if response.parsed is None:
            return
        by_id = {c.cluster_id: c for c in unknown}
        for item in response.parsed.items:
            cluster = by_id.get(item.cluster_id)
            if cluster is not None and item.likely_category in CATEGORY_CAUSES:
                cluster.category = item.likely_category  # only categories from the fixed list are accepted

    def summarize(self, out: LogAnalysisOutput) -> tuple[str, float | None, list[str]]:
        return out.summary, out.confidence, [e.key for e in out.evidence]


def default_window(alert_time: datetime) -> tuple[datetime, datetime]:
    return alert_time - timedelta(minutes=15), alert_time + timedelta(seconds=30)
