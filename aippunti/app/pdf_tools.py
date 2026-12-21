"""Conversione Markdown testuale in PDF, usando ReportLab (senza API esterne).

V2: titoli, paragrafi, elenchi e blocchi di codice. Non supporta ancora
formule LaTeX, tabelle complesse, immagini e diagrammi embedded.
"""
from __future__ import annotations

import io
import re
from html import escape
from pathlib import Path


def _get_fonts():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    # Non distribuiamo font di terzi nel progetto. Utilizziamo font già installati.
    candidates = (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
    )
    for font in candidates:
        if font.is_file():
            try:
                pdfmetrics.registerFont(TTFont("AippuntiUnicode", str(font)))
                return "AippuntiUnicode"
            except Exception:
                pass
    return "Helvetica"  # Fallback: i simboli non latin-1 potrebbero mancare.


def markdown_to_pdf(content: str) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, KeepTogether

    if not content.strip():
        raise ValueError("Il documento Markdown è vuoto")
    font = _get_fonts()
    normal = ParagraphStyle("NormalNotes", fontName=font, fontSize=10.4, leading=15.3,
                            textColor=colors.HexColor("#263238"), spaceAfter=8, alignment=TA_LEFT)
    styles = {level: ParagraphStyle(
        f"Heading{level}Notes", parent=normal, fontSize={1: 18, 2: 14.5, 3: 12.5}.get(level, 11),
        leading={1: 23, 2: 19, 3: 16}.get(level, 15), textColor=colors.HexColor("#162536"),
        spaceBefore=13 if level > 1 else 10, spaceAfter=7, keepWithNext=True,
    ) for level in range(1, 7)}
    bullet = ParagraphStyle("BulletNotes", parent=normal, leftIndent=13, firstLineIndent=-9)
    code = ParagraphStyle("CodeNotes", parent=normal, fontSize=9, leading=12, leftIndent=11)

    def inline_format(line: str) -> str:
        safe = escape(line)
        # Renderizzazione prudente di enfasi semplici, senza interpretare HTML delle fonti.
        safe = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", safe)
        safe = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<i>\1</i>", safe)
        return safe

    story = []
    pending: list[str] = []
    code_lines: list[str] = []
    code_mode = False

    def flush_paragraph():
        if pending:
            story.append(Paragraph(inline_format(" ".join(pending)), normal))
            pending.clear()

    for raw in content.splitlines():
        line = raw.rstrip()
        if line.strip().startswith("```"):
            flush_paragraph()
            if code_mode:
                for c in code_lines:
                    story.append(Paragraph(escape(c) or "&nbsp;", code))
                code_lines.clear()
            code_mode = not code_mode
            continue
        if code_mode:
            code_lines.append(line)
            continue
        if not line.strip():
            flush_paragraph()
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", line)
        if heading:
            flush_paragraph()
            story.append(Paragraph(inline_format(heading.group(2)), styles[len(heading.group(1))]))
            continue
        list_match = re.match(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)(.+)", line)
        if list_match:
            flush_paragraph()
            story.append(Paragraph("• " + inline_format(list_match.group(1)), bullet))
            continue
        if line.startswith("> "):
            flush_paragraph()
            story.append(Paragraph(inline_format(line[2:]), bullet))
            continue
        pending.append(line.strip())
    flush_paragraph()
    if code_lines:
        for c in code_lines:
            story.append(Paragraph(escape(c) or "&nbsp;", code))
    if not story:
        raise ValueError("Non ci sono paragrafi nel Markdown")

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, rightMargin=21 * mm, leftMargin=21 * mm,
                            topMargin=22 * mm, bottomMargin=20 * mm,
                            title="AIppunti - Appunti universitari", author="AIppunti")
    def footer(canvas, document):
        canvas.saveState()
        canvas.setFont(font, 8)
        canvas.setFillColor(colors.HexColor("#657786"))
        canvas.drawRightString(A4[0] - 21 * mm, 12 * mm, f"AIppunti | {document.page}")
        canvas.restoreState()
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    pdf = buf.getvalue()
    # Controllo strutturale e testo PDF estraibile.
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(pdf))
    if not reader.pages or not any((p.extract_text() or "").strip() for p in reader.pages):
        raise ValueError("PDF generato ma testo non estraibile")
    return pdf
