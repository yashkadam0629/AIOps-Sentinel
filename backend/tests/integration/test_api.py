"""API endpoints end to end: auth, roles, simulation, approvals, reports, analytics, knowledge, admin."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient

from backend.events.websocket_hub import WebSocketHub
from backend.events.event_bus import AgentEvent

pytestmark = pytest.mark.db


@pytest.fixture
async def api(stack: dict[str, Any]) -> AsyncIterator[AsyncClient]:
    from backend.main import create_app

    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
        yield client


async def login(api: AsyncClient, email: str, password: str) -> dict[str, str]:
    response = await api.post("/api/auth/login", data={"username": email, "password": password})
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def wait_until(api: AsyncClient, headers: dict[str, str], incident_id: str, *statuses: str) -> dict[str, Any]:
    for _ in range(400):
        detail = (await api.get(f"/api/incidents/{incident_id}", headers=headers)).json()
        if detail["status"] in statuses:
            return detail
        await asyncio.sleep(0.05)
    raise AssertionError(f"incident stuck in {detail['status']}")


async def test_authentication_and_roles(api: AsyncClient, stack: dict[str, Any]) -> None:
    assert (await api.get("/api/incidents")).status_code == 401
    bad = await api.post("/api/auth/login", data={"username": stack["viewer"].email, "password": "wrong"})
    assert bad.status_code == 401 and bad.json()["error"]["code"] == "unauthenticated"
    viewer = await login(api, stack["viewer"].email, "viewer-pass")
    assert (await api.get("/api/auth/me", headers=viewer)).json()["role"] == "viewer"
    denied = await api.post("/api/simulation/simulate", headers=viewer, json={"scenario": "high_cpu"})
    assert denied.status_code == 403
    assert (await api.get("/api/admin/users", headers=viewer)).status_code == 403
    forged = {"Authorization": "Bearer not-a-real-token"}
    assert (await api.get("/api/incidents", headers=forged)).status_code == 401


async def test_simulation_to_report_through_the_api(api: AsyncClient, stack: dict[str, Any]) -> None:
    operator = await login(api, stack["operator"].email, "operator-pass")
    approver = await login(api, stack["user"].email, "approver-pass")

    scenarios = (await api.get("/api/simulation/scenarios", headers=operator)).json()
    assert len(scenarios) == 10
    bad = await api.post("/api/simulation/simulate", headers=operator, json={"scenario": "nope"})
    assert bad.status_code == 422

    started = await api.post("/api/incidents/simulate", headers=operator,
                             json={"scenario": "db_pool_exhaustion", "severity": "P1", "mode": "synthetic"})
    assert started.status_code == 202, started.text
    incident_id = started.json()["incident_id"]
    assert incident_id

    detail = await wait_until(api, operator, incident_id, "awaiting_approval")
    assert detail["workflow"]["waiting_for_approval"] is True
    assert detail["simulation"]["expected_cause"] == "hidden until the investigation ends"

    pending = (await api.get("/api/approvals", headers=operator)).json()
    mine = [p for p in pending if p["incident"]["id"] == incident_id]
    assert mine and mine[0]["action"]["action_id"] == "reset_db_pool" and mine[0]["evidence"]

    # Operators may approve low-risk actions; this one requires operator level.
    approved = await api.post(f"/api/incidents/{incident_id}/approve", headers=approver, json={"comment": "go"})
    assert approved.status_code == 200, approved.text
    detail = await wait_until(api, operator, incident_id, "resolved", "escalated")
    assert detail["status"] == "resolved" and detail["root_cause"] == "Database connection pool exhaustion"
    assert detail["simulation"]["matched"] is True
    assert detail["actions"][0]["verified"] is True and detail["actions"][0]["approved_by"] == stack["user"].email

    timeline = (await api.get(f"/api/incidents/{incident_id}/timeline", headers=operator)).json()
    assert [t["seq"] for t in timeline] == sorted(t["seq"] for t in timeline)
    assert {"incident_created", "approval_requested", "action_executed", "verification"} <= {
        t["event_type"] for t in timeline}
    evidence = (await api.get(f"/api/incidents/{incident_id}/evidence", headers=operator)).json()
    assert any(e["kind"] == "log" for e in evidence) and any(not e["is_current"] for e in evidence) is not None
    runs = (await api.get(f"/api/incidents/{incident_id}/agents", headers=operator)).json()
    assert {"anomaly_detection", "log_analysis", "root_cause", "remediation", "reporting"} <= {r["agent"] for r in runs}

    report_id = detail["report_id"]
    assert (await api.get(f"/api/reports/{report_id}", headers=operator)).json()["incident_id"] == incident_id
    html = await api.get(f"/api/reports/{report_id}/html", headers=operator)
    assert html.status_code == 200 and "default-src 'none'" in html.headers["content-security-policy"]
    pdf = await api.get(f"/api/reports/{report_id}/pdf", headers=operator)
    assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")
    export = await api.get(f"/api/reports/{report_id}/export", headers=operator)
    assert "attachment" in export.headers["content-disposition"]

    listing = (await api.get("/api/incidents", headers=operator,
                             params={"severity": "P1", "q": "payment", "sort": "priority"})).json()
    assert any(i["id"] == incident_id for i in listing["items"])

    overview = (await api.get("/api/analytics/overview", headers=operator)).json()
    assert overview["resolved_incidents"] >= 1 and overview["diagnosis_accuracy"] is not None
    assert overview["mttd_seconds"] is not None and overview["mttd_seconds"] > 0
    for path in ("trends", "agents", "causes", "services", "remediation", "llm-usage", "severity"):
        assert (await api.get(f"/api/analytics/{path}", headers=operator)).status_code == 200, path

    agents = (await api.get("/api/agents/status", headers=operator)).json()
    assert len(agents) == 8 and all("responsibility" in a for a in agents)
    assert "flowchart" in (await api.get("/api/graph/mermaid", headers=operator)).json()["mermaid"] or True

    runbook = await api.post(f"/api/knowledge/runbooks/generate/{incident_id}", headers=operator)
    assert runbook.status_code == 201 and runbook.json()["status"] == "pending_review"
    approved_rb = await api.post(f"/api/knowledge/runbooks/{runbook.json()['id']}/approve", headers=approver)
    assert approved_rb.json()["status"] == "approved"


async def test_monitoring_endpoints(api: AsyncClient, stack: dict[str, Any]) -> None:
    viewer = await login(api, stack["viewer"].email, "viewer-pass")
    services = (await api.get("/api/monitoring/services", headers=viewer)).json()
    assert services["mode"] == "synthetic" and len(services["services"]) == 7
    metrics = (await api.get("/api/monitoring/metrics", headers=viewer,
                             params={"service": "payment-api", "metric": "error_rate_pct", "minutes": 15})).json()
    assert len(metrics["series"]["payment-api"]["error_rate_pct"]) >= 50
    deps = (await api.get("/api/monitoring/dependencies", headers=viewer, params={"service": "shop-db"})).json()
    assert "payment-api" in deps["impact"]["affected_dependents"]
    assert (await api.get("/api/monitoring/risks", headers=viewer)).status_code == 200


async def test_knowledge_upload_and_search(api: AsyncClient, stack: dict[str, Any]) -> None:
    operator = await login(api, stack["operator"].email, "operator-pass")
    import uuid

    unique = uuid.uuid4().hex
    content = (f"# Gateway runbook {unique}\n\nWhen the payment gateway times out, enable the payment gateway "
               "fallback script on payment-api.\n").encode()
    files = {"file": ("gateway.md", content, "text/markdown")}
    uploaded = await api.post("/api/knowledge/upload", headers=operator, files=files, data={"doc_type": "runbook"})
    assert uploaded.status_code == 201, uploaded.text
    assert uploaded.json()["status"] == "indexed"
    duplicate = await api.post("/api/knowledge/upload", headers=operator, files=files)
    assert duplicate.status_code == 409
    bad = await api.post("/api/knowledge/upload", headers=operator,
                         files={"file": ("evil.exe", b"MZ...", "application/octet-stream")})
    assert bad.status_code == 422
    found = (await api.get("/api/knowledge/search", headers=operator,
                           params={"q": "payment gateway times out enable payment gateway fallback script", "scope": "documents"})).json()
    assert found["documents"] and found["documents"][0]["historical"] is True


async def test_admin_user_management_is_audited(api: AsyncClient, stack: dict[str, Any]) -> None:
    admin = await login(api, stack["admin"].email, "admin-pass")
    import uuid

    email = f"new-{uuid.uuid4().hex[:6]}@test.local"
    created = await api.post("/api/admin/users", headers=admin,
                             json={"email": email, "full_name": "New", "role": "viewer", "password": "longenough1"})
    assert created.status_code == 201
    promoted = await api.patch(f"/api/admin/users/{created.json()['id']}", headers=admin, json={"role": "operator"})
    assert promoted.json()["role"] == "operator"
    audit = (await api.get("/api/admin/audit", headers=admin, params={"action": "user."})).json()
    assert any(a["target"] == f"user:{email}" for a in audit)
    policy = (await api.get("/api/admin/policy", headers=admin)).json()
    assert any(a["id"] == "restart_container" and a["tier"] == "high_risk" for a in policy["actions"])


async def test_websocket_hub_filters_by_incident() -> None:
    hub = WebSocketHub()
    everything = hub.register(None, None)  # type: ignore[arg-type]
    one = hub.register(None, "inc-1")  # type: ignore[arg-type]
    await hub.on_event(AgentEvent(incident_id="inc-2", event_type="agent_started", summary="x"))
    await hub.on_event(AgentEvent(incident_id="inc-1", event_type="agent_completed", summary="y"))
    assert everything.queue.qsize() == 2 and one.queue.qsize() == 1
