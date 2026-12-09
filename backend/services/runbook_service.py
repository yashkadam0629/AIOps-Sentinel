"""Automated runbook generation (advanced feature D).

Drafts a troubleshooting runbook from a resolved incident's report. Drafts are
stored as `pending_review` and only enter the trusted knowledge base after an
approver accepts them (POST /api/knowledge/runbooks/{id}/approve).
"""

from __future__ import annotations

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.llm.base import LLMRequest
from backend.llm.factory import get_llm
from backend.models import IncidentReport, RunbookDraft
from backend.models.enums import RunbookStatus
from backend.schemas.agent_schema import IncidentReportData
from backend.services.incident_service import get_incident
from backend.utils.exceptions import ConflictError


class RunbookText(BaseModel):
    markdown: str


def template_runbook(report: IncidentReportData) -> str:
    lines = [
        f"# Runbook: {report.root_cause}",
        "",
        f"Generated from {report.incident_code} ({report.title}). Review before use.",
        "",
        "## Symptoms",
        *[f"- {f}" for f in report.monitoring_findings[:5]],
        *[f"- Log pattern: `{f}`" for f in report.log_findings[:3]],
        "",
        "## How to confirm",
        *[f"- {e}" for e in report.supporting_evidence[:5]],
        "",
        "## Recovery",
        *[f"{i}. {a}" for i, a in enumerate(report.actions_executed or report.actions_recommended, start=1)],
        "",
        "## Verify",
        f"- {report.recovery_verification}",
        "",
        "## Prevention",
        *[f"- {p}" for p in report.preventive_recommendations],
    ]
    return "\n".join(lines)


async def draft_runbook(session: AsyncSession, incident_id: str) -> RunbookDraft:
    incident = await get_incident(session, incident_id)
    row = await session.scalar(select(IncidentReport).where(IncidentReport.incident_id == incident.id))
    if row is None:
        raise ConflictError("The incident has no report yet")
    report = IncidentReportData.model_validate(row.report)
    fallback = RunbookText(markdown=template_runbook(report))
    response = await get_llm().generate(LLMRequest(
        agent_name="reporting", task="runbook_draft", incident_id=str(incident.id),
        system="You turn incident reports into concise troubleshooting runbooks in Markdown. Use only facts from the "
               "report. Recovery steps may only reference the actions listed. Keep the section headings given.",
        prompt=f"Report JSON:\n{row.report}\n\nImprove this draft without adding new facts:\n{fallback.markdown}",
        response_schema=RunbookText, fallback=fallback, max_output_tokens=1200,
    ))
    content = (response.parsed or fallback).markdown.strip()
    draft = RunbookDraft(source_incident_id=incident.id, title=f"Runbook: {report.root_cause}"[:200],
                         content=content, status=RunbookStatus.PENDING_REVIEW)
    session.add(draft)
    await session.commit()
    return draft
