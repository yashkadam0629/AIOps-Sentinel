"""Incident report endpoints: list, JSON, HTML view, PDF download, JSON export."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy import select

from backend.config import DATA_DIR
from backend.dependencies import SessionDep
from backend.models import Incident, IncidentReport
from backend.security.permissions import Viewer
from backend.utils.exceptions import NotFoundError

router = APIRouter(prefix="/api/reports", tags=["reports"])


async def _get(session: SessionDep, report_id: uuid.UUID) -> IncidentReport:
    report = await session.get(IncidentReport, report_id)
    if report is None:
        raise NotFoundError("Report not found")
    return report


@router.get("")
async def list_reports(session: SessionDep, _: Viewer, limit: int = 100, q: str | None = None) -> list[dict[str, Any]]:
    stmt = (select(IncidentReport, Incident).join(Incident, Incident.id == IncidentReport.incident_id)
            .order_by(IncidentReport.generated_at.desc()).limit(min(limit, 500)))
    if q:
        stmt = stmt.where(Incident.code.ilike(f"%{q}%") | Incident.title.ilike(f"%{q}%"))
    rows = (await session.execute(stmt)).all()
    return [{"id": str(r.id), "incident_id": str(i.id), "incident_code": i.code, "title": r.title,
             "severity": i.severity.value, "status": i.status.value, "generated_at": r.generated_at.isoformat(),
             "root_cause": r.report.get("root_cause"), "confidence": r.report.get("confidence"),
             "resolution_seconds": r.report.get("resolution_seconds"), "has_pdf": bool(r.pdf_path)}
            for r, i in rows]


@router.get("/{report_id}")
async def get_report(report_id: uuid.UUID, session: SessionDep, _: Viewer) -> dict[str, Any]:
    report = await _get(session, report_id)
    return {"id": str(report.id), "incident_id": str(report.incident_id), **report.report}


@router.get("/{report_id}/html", response_class=HTMLResponse)
async def report_html(report_id: uuid.UUID, session: SessionDep, _: Viewer) -> HTMLResponse:
    report = await _get(session, report_id)
    # Rendered from escaped templates; the CSP blocks scripts even if content were tampered with.
    return HTMLResponse(report.html, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


@router.get("/{report_id}/pdf")
async def report_pdf(report_id: uuid.UUID, session: SessionDep, _: Viewer) -> FileResponse:
    report = await _get(session, report_id)
    if not report.pdf_path:
        raise NotFoundError("No PDF for this report")
    path = (DATA_DIR / "reports" / report.pdf_path).resolve()
    if path.parent != (DATA_DIR / "reports").resolve() or not path.exists():
        raise NotFoundError("PDF file missing")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.get("/{report_id}/export")
async def export_json(report_id: uuid.UUID, session: SessionDep, _: Viewer) -> JSONResponse:
    report = await _get(session, report_id)
    code = report.report.get("incident_code", "incident")
    return JSONResponse(report.report, headers={"Content-Disposition": f'attachment; filename="{code}.json"'})
