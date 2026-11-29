"""Build a letter's content from a file's rule results (facts only) and render its plain
text, HTML and PDF. Everything dynamic is escaped: client headings, rule texts and analyst
edits can contain anything, including markup (ADR 0017)."""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from collections.abc import Sequence
from html import escape
from typing import Any
from xml.sax.saxutils import escape as xml_escape

from ai_platform_auth import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from claims_onboarding import service
from claims_onboarding.letters import template as T
from claims_onboarding.models import (
    ColumnMapping,
    FileColumn,
    MappingStatus,
    RuleDefinition,
    RuleResult,
    Severity,
)

SEVERITY_LABEL = {"blocker": "Must fix", "warning": "Please check"}


def header_by_target(session: Session, scope: TenantScope, file_id: uuid.UUID) -> dict[str, str]:
    """Approved mappings of a file: target field -> the client's own column heading."""
    return {
        m.target_field: h
        for m, h in session.execute(
            select(ColumnMapping, FileColumn.header)
            .join(FileColumn, (FileColumn.tenant_id == ColumnMapping.tenant_id)
                  & (FileColumn.id == ColumnMapping.file_column_id))
            .where(ColumnMapping.tenant_id == scope.tenant_id,
                   ColumnMapping.file_id == file_id,
                   ColumnMapping.status == MappingStatus.APPROVED)
        ).all()
    }  # fmt: skip


def facts(session: Session, scope: TenantScope, file_id: uuid.UUID) -> list[dict[str, Any]]:
    """One entry per failing rule: rule, severity, the client's own column heading, how
    many rows failed, up to three example row numbers. Blockers first."""
    results = session.execute(
        select(RuleResult, RuleDefinition)
        .join(RuleDefinition, (RuleDefinition.tenant_id == RuleResult.tenant_id)
              & (RuleDefinition.id == RuleResult.rule_definition_id))
        .where(RuleResult.tenant_id == scope.tenant_id, RuleResult.file_id == file_id,
               RuleResult.failed_rows > 0)
    ).all()  # fmt: skip
    headers = header_by_target(session, scope, file_id)
    client = service.get_client(session, scope, service.get_file(session, scope, file_id).client_id)
    out = []
    for result, rule in results:
        found = rule.target_field in headers
        text = rule.rule_text
        if rule.rule_type == "date" and rule.params.get("format") == "client":
            text = f"date {client.date_format}"  # say which format, not "client"
        out.append({
            "key": rule.rule_key,
            "rule": f"{rule.target_field}: {text}",
            "severity": result.severity,
            "column": headers.get(rule.target_field),
            "failed_rows": result.failed_rows,
            "example_rows": [e["row"] for e in result.examples if "row" in e][: T.MAX_EXAMPLE_ROWS],
            "fix": T.fix_for(rule.rule_type, found=found),
        })  # fmt: skip
    return sorted(out, key=lambda i: (i["severity"] != Severity.BLOCKER, i["column"] or "",
                                      i["key"]))  # fmt: skip


def facts_hash(issues: Sequence[dict[str, Any]]) -> str:
    """A fingerprint of the facts only (not the editable wording), to notice that the rules
    were run again after a draft was written."""
    keep = [{k: i[k] for k in ("key", "severity", "failed_rows", "example_rows")} for i in issues]
    return hashlib.sha256(json.dumps(keep, sort_keys=True).encode()).hexdigest()


def build_content(session: Session, scope: TenantScope, file_id: uuid.UUID, *, source: str,
                  reason: str | None = None) -> dict[str, Any]:  # fmt: skip
    file = service.get_file(session, scope, file_id)
    client = service.get_client(session, scope, file.client_id)
    issues = facts(session, scope, file_id)
    blockers = sum(1 for i in issues if i["severity"] == Severity.BLOCKER)
    return {
        "template_version": T.TEMPLATE_VERSION,
        "source": source,
        "client_code": client.code,
        "file_sequence": file.sequence,
        "rows": file.row_count,
        "summary": T.summary_for(
            source=source,
            client_code=client.code,
            sequence=file.sequence,
            rows=file.row_count,
            issues=len(issues),
            blockers=blockers,
            reason=reason,
        ),  # fmt: skip
        "issues": issues,
        "closing": T.CLOSING,
        "facts_hash": facts_hash(issues),
    }


# ---------------------------------------------------------------- rendering


def _rows_text(i: dict[str, Any]) -> str:
    rows = ", ".join(str(r) for r in i["example_rows"]) or "-"
    return rows


def to_text(c: dict[str, Any]) -> str:
    """The whole letter as plain text (what the PII check reads and what is stored)."""
    lines = [
        f"Issue letter for {c['client_code']}, file {c['file_sequence']}",
        "",
        c["summary"],
        "",
    ]
    for n, i in enumerate(c["issues"], 1):
        column = i["column"] or "(not found in your file)"
        lines += [
            f"{n}. {i['rule']} [{SEVERITY_LABEL.get(i['severity'], i['severity'])}]",
            f"   Column: {column}",
            f"   Rows affected: {i['failed_rows']:,}; for example rows {_rows_text(i)}",
            f"   How to fix: {i['fix']}",
            "",
        ]
    lines.append(c["closing"])
    return "\n".join(lines)


_STYLE = (
    "body{font:15px/1.5 system-ui,sans-serif;max-width:46rem;margin:2rem auto;padding:0 1rem;"
    "color:#1b1f24}h1{font-size:1.3rem}table{border-collapse:collapse;width:100%;margin:.5rem 0}"
    "th,td{border:1px solid #c9d1d9;padding:.4rem .6rem;text-align:left;vertical-align:top}"
    "th{width:9rem;background:#f4f6f8}.must{color:#a40e26;font-weight:600}"
    ".check{color:#8a5a00;font-weight:600}"
)


def to_html(c: dict[str, Any]) -> str:
    """A self-contained page: no scripts, no external resources, every value escaped."""
    e = escape
    parts = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        f"<title>Issue letter: {e(c['client_code'])}, file {c['file_sequence']}</title>",
        f"<style>{_STYLE}</style></head><body>",
        f"<h1>Issue letter for {e(c['client_code'])}, file {c['file_sequence']}</h1>",
        f"<p>{e(c['summary'])}</p>",
    ]
    for n, i in enumerate(c["issues"], 1):
        cls = "must" if i["severity"] == Severity.BLOCKER else "check"
        column = e(i["column"]) if i["column"] else "<em>not found in your file</em>"
        parts.append(
            f"<h2>{n}. {e(i['rule'])}</h2><table>"
            f"<tr><th>Severity</th><td class='{cls}'>"
            f"{e(SEVERITY_LABEL.get(i['severity'], i['severity']))}</td></tr>"
            f"<tr><th>Column</th><td>{column}</td></tr>"
            f"<tr><th>Rows affected</th><td>{i['failed_rows']:,}</td></tr>"
            f"<tr><th>Example rows</th><td>{e(_rows_text(i))}</td></tr>"
            f"<tr><th>How to fix</th><td>{e(i['fix'])}</td></tr></table>"
        )
    parts.append(f"<p>{e(c['closing'])}</p></body></html>")
    return "".join(parts)


def to_pdf(c: dict[str, Any]) -> bytes:
    """The same letter as a PDF (ReportLab). Text goes through ``xml_escape``: Paragraph reads
    a small markup language, so an unescaped ``<`` would be interpreted."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    styles = getSampleStyleSheet()
    cell = styles["BodyText"]

    def p(text: str, style: Any = cell) -> Paragraph:  # noqa: ANN401 - reportlab style
        return Paragraph(xml_escape(text), style)

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=16 * mm, bottomMargin=16 * mm,
                            title=f"Issue letter {c['client_code']}", author="Claims onboarding",
                            invariant=True)  # fmt: skip
    story: list[Any] = [p(f"Issue letter for {c['client_code']}, file {c['file_sequence']}",
                          styles["Heading1"]), p(c["summary"]), Spacer(1, 8)]  # fmt: skip
    for n, i in enumerate(c["issues"], 1):
        story.append(p(f"{n}. {i['rule']}", styles["Heading3"]))
        rows = [
            ["Severity", SEVERITY_LABEL.get(i["severity"], i["severity"])],
            ["Column", i["column"] or "(not found in your file)"],
            ["Rows affected", f"{i['failed_rows']:,}"],
            ["Example rows", _rows_text(i)],
            ["How to fix", i["fix"]],
        ]
        table = Table([[p(k), p(v)] for k, v in rows], colWidths=[34 * mm, 136 * mm])
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#c9d1d9")),
                                   ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#f4f6f8")),
                                   ("VALIGN", (0, 0), (-1, -1), "TOP")]))  # fmt: skip
        story += [table, Spacer(1, 6)]
    story.append(p(c["closing"]))
    doc.build(story)
    return out.getvalue()
