"""Live adapters with mocked Prometheus responses and a temporary log directory."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import respx

from backend.infrastructure.prometheus_client import PrometheusClient
from backend.simulation.live_chaos import SCENARIO_FAULTS
from backend.simulation.scenario_generator import SCENARIOS
from backend.sources.live import FileLogSource, PrometheusMetricsSource, _query
from backend.utils.helpers import utcnow

PROM = "http://prom.test"


def test_every_scenario_has_a_live_fault() -> None:
    assert set(SCENARIO_FAULTS) == set(SCENARIOS)


def test_promql_targets_the_service_label() -> None:
    q = _query("payment-api", "error_rate_pct")
    assert q is not None and 'service="payment-api"' in q and "{s}" not in q
    assert _query("shop-db", "availability") == "max(shop_db_up)"
    assert _query("shop-db", "cpu_pct") is None


@respx.mock
async def test_series_parses_and_skips_nan() -> None:
    now = utcnow().timestamp()
    respx.get(f"{PROM}/api/v1/query_range").mock(return_value=httpx.Response(200, json={
        "status": "success", "data": {"resultType": "matrix", "result": [
            {"metric": {}, "values": [[now - 30, "1.5"], [now - 15, "NaN"], [now, "42.5"]]}]}}))
    src = PrometheusMetricsSource(PrometheusClient(PROM))
    points = await src.series("payment-api", "error_rate_pct", utcnow() - timedelta(minutes=1), utcnow())
    assert [p.value for p in points] == [1.5, 42.5]


@respx.mock
async def test_snapshot_collects_available_metrics() -> None:
    respx.get(f"{PROM}/api/v1/query").mock(return_value=httpx.Response(200, json={
        "status": "success", "data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "7"]}]}}))
    snap = await PrometheusMetricsSource(PrometheusClient(PROM)).snapshot(["orders-api"])
    assert snap["orders-api"]["cpu_pct"] == 7.0 and len(snap["orders-api"]) == 8


async def test_file_log_source_reads_window(tmp_path: Path) -> None:
    now = utcnow()
    lines = [
        {"ts": (now - timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "service": "payment-api",
         "level": "ERROR", "message": "old"},
        {"ts": (now - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%S.000Z"), "service": "payment-api",
         "level": "ERROR", "message": "QueuePool limit of size 5 overflow 0 reached"},
    ]
    (tmp_path / "payment-api.log").write_text("\n".join(json.dumps(x) for x in lines) + "\nnot json\n")
    records = await FileLogSource(tmp_path).fetch(now - timedelta(minutes=10), now)
    assert [r.message for r in records] == ["QueuePool limit of size 5 overflow 0 reached"]
    assert records[0].id.startswith("payment-api-")
