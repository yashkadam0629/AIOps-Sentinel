"""Render incident reports to HTML (Jinja2) and PDF (ReportLab, pure Python, works on Windows)."""

from __future__ import annotations

from io import BytesIO
from xml.sax.saxutils import escape

from jinja2 import Environment, FileSystemLoader, select_autoescape
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import ListFlowable, ListItem, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from backend.config import BACKEND_DIR
from backend.schemas.agent_schema import IncidentReportData

_env = Environment(
    loader=FileSystemLoader(str(BACKEND_DIR / "templates")),
    autoescape=select_autoescape(["html", "j2"]),  # log text is untrusted: always escaped
)

SEVERITY_COLORS = {"P1": "#e11d48", "P2": "#d97706", "P3": "#ca8a04", "P4": "#64748b"}


def render_html(report: IncidentReportData) -> str:
    return _env.get_template("report.html.j2").render(r=report)


def render_pdf(report: IncidentReportData) -> bytes:
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"{report.incident_code} {report.title}", author="AIOps Sentinel")
    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["BodyText"], fontSize=9.5, leading=13)
    small = ParagraphStyle("small", parent=body, fontSize=8.5, leading=11, textColor=colors.HexColor("#4b5563"))
    h1 = ParagraphStyle("h1", parent=styles["Heading1"], fontSize=17, spaceAfter=2)
    h2 = ParagraphStyle("h2", parent=styles["Heading2"], fontSize=12, spaceBefore=10, spaceAfter=4,
                        textColor=colors.HexColor("#111827"))

    def p(text: str, style: ParagraphStyle = body) -> Paragraph:
        return Paragraph(escape(text), style)

    def bullets(items: list[str], empty: str = "None") -> ListFlowable:
        items = items or [empty]
        return ListFlowable([ListItem(p(i), leftIndent=10) for i in items], bulletType="bullet", start="-",
                            leftIndent=10)

    sev_color = SEVERITY_COLORS.get(report.severity.value, "#64748b")
    story = [
        Paragraph(escape(report.title), h1),
        Paragraph(f'{escape(report.incident_code)} &nbsp; <font color="{sev_color}"><b>{report.severity.value}</b></font>'
                  f' &nbsp; status {escape(report.status)} &nbsp; generated '
                  f'{report.generated_at.strftime("%Y-%m-%d %H:%M UTC")}', small),
        Spacer(1, 6),
        Paragraph("Executive summary", h2), p(report.executive_summary),
    ]
    overview = [
        ["Affected services", ", ".join(report.affected_services)],
        ["Detected", report.detected_at.strftime("%Y-%m-%d %H:%M:%S UTC")],
        ["Resolved", report.resolved_at.strftime("%Y-%m-%d %H:%M:%S UTC") if report.resolved_at else "not resolved"],
        ["Resolution time", f"{report.resolution_seconds / 60:.1f} min" if report.resolution_seconds is not None else "-"],
        ["Root cause", report.root_cause],
        ["Confidence", f"{report.confidence:.0%}"],
        ["Verification", report.recovery_verification],
    ]
    table = Table([[p(k, small), p(v)] for k, v in overview], colWidths=[40 * mm, 134 * mm])
    table.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e5e7eb")),
                               ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [Paragraph("Overview", h2), table]
    for title, items, empty in (
        ("Supporting evidence", report.supporting_evidence, "None recorded"),
        ("Monitoring findings", report.monitoring_findings, "None"),
        ("Anomaly detection", report.anomaly_findings, "No statistical anomalies"),
        ("Log analysis", report.log_findings, "No error patterns"),
        ("Historical context (not proof of the current cause)", report.historical_findings, "None retrieved"),
        ("Actions recommended", report.actions_recommended, "None"),
        ("Approvals", report.actions_approved, "None"),
        ("Actions executed", report.actions_executed, "None"),
        ("Preventive recommendations", report.preventive_recommendations, "None"),
    ):
        story += [Paragraph(title, h2), bullets(items, empty)]

    rows = [[p("Time (UTC)", small), p("Agent", small), p("Event", small)]] + [
        [p(t.ts.strftime("%H:%M:%S"), small), p(t.agent or "-", small),
         p(t.event + (f" - {t.detail}" if t.detail else ""), small)]
        for t in report.timeline
    ]
    timeline = Table(rows, colWidths=[24 * mm, 34 * mm, 116 * mm], repeatRows=1)
    timeline.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3f4f6")),
                                  ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#e5e7eb")),
                                  ("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [Paragraph("Investigation timeline", h2), timeline]
    doc.build(story)
    return buffer.getvalue()
