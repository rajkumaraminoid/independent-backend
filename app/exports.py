from __future__ import annotations

import io
import time
from pathlib import Path

from docx import Document
from fpdf import FPDF


def _fmt_time(secs: float) -> str:
    s = int(secs or 0)
    return f"{s // 60:02d}:{s % 60:02d}"


def _point_text(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or "")
    return str(item)


def export_txt(rec: dict) -> str:
    lines = [
        rec["title"],
        f"Created: {time.strftime('%Y-%m-%d %H:%M', time.localtime(rec['created']))}",
        f"Duration: {_fmt_time(rec.get('duration', 0))} | Status: {rec['status']}",
        "Note: AI draft, verify before use.",
        "",
    ]
    s = rec.get("summary") or {}
    if s.get("summary"):
        lines += ["SUMMARY", s["summary"], ""]
    for key, label in (
        ("keyPoints", "KEY POINTS"),
        ("decisions", "DECISIONS"),
        ("datesAndNumbers", "DATES AND NUMBERS"),
        ("openQuestions", "OPEN QUESTIONS"),
    ):
        items = s.get(key) or []
        if items:
            lines.append(label)
            for item in items:
                lines.append(f"- {_point_text(item)}")
            lines.append("")
    if s.get("actionItems"):
        lines.append("ACTION ITEMS")
        for a in s["actionItems"]:
            meta = [x for x in [a.get("owner"), a.get("dueDate"), a.get("priority")] if x]
            suffix = f" ({', '.join(meta)})" if meta else ""
            lines.append(f"- {a.get('task', '')}{suffix}")
        lines.append("")
    if s.get("speakerSummaries"):
        lines.append("PER-SPEAKER NOTES")
        names = rec.get("speakers") or {}
        for sp in s["speakerSummaries"]:
            lines.append(f"{names.get(sp.get('speaker'), sp.get('speaker'))}:")
            for p in sp.get("points") or []:
                lines.append(f"  - {_point_text(p)}")
        lines.append("")
    if rec.get("segments"):
        names = rec.get("speakers") or {}
        lines.append("TRANSCRIPT")
        for seg in rec["segments"]:
            sp_name = names.get(seg["speaker"], seg["speaker"])
            lines.append(f"[{_fmt_time(seg['start'])}] {sp_name}: {seg['text']}")
    return "\n".join(lines)


def export_docx(rec: dict) -> bytes:
    doc = Document()
    doc.add_heading(rec["title"], level=1)
    doc.add_paragraph(
        f"Created: {time.strftime('%Y-%m-%d %H:%M', time.localtime(rec['created']))} | "
        f"Duration: {_fmt_time(rec.get('duration', 0))} | AI draft, verify before use."
    )
    s = rec.get("summary") or {}
    if s.get("summary"):
        doc.add_heading("Summary", level=2)
        doc.add_paragraph(s["summary"])
    for key, label in (
        ("keyPoints", "Key Points"),
        ("decisions", "Decisions"),
        ("datesAndNumbers", "Dates and Numbers"),
        ("openQuestions", "Open Questions"),
    ):
        items = s.get(key) or []
        if items:
            doc.add_heading(label, level=2)
            for item in items:
                doc.add_paragraph(_point_text(item), style="List Bullet")
    if s.get("actionItems"):
        doc.add_heading("Action Items", level=2)
        for a in s["actionItems"]:
            meta = [x for x in [a.get("owner"), a.get("dueDate"), a.get("priority")] if x]
            suffix = f" ({', '.join(meta)})" if meta else ""
            doc.add_paragraph(f"{a.get('task', '')}{suffix}", style="List Bullet")
    if rec.get("segments"):
        names = rec.get("speakers") or {}
        doc.add_heading("Transcript", level=2)
        for seg in rec["segments"]:
            sp_name = names.get(seg["speaker"], seg["speaker"])
            doc.add_paragraph(f"[{_fmt_time(seg['start'])}] {sp_name}: {seg['text']}")
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_pdf(rec: dict) -> bytes:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Use a Unicode TTF font if present on the host OS, otherwise fall back safely to Helvetica.
    font_family = "Helvetica"
    for candidate in (
        Path("C:/Windows/Fonts/Nirmala.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    ):
        if candidate.exists():
            try:
                pdf.add_font("UniFont", "", str(candidate))
                font_family = "UniFont"
                break
            except Exception:
                pass

    def safe(txt: str) -> str:
        if font_family == "UniFont":
            return txt
        return txt.encode("latin-1", "replace").decode("latin-1")

    pdf.set_font(font_family, size=11)
    for line in export_txt(rec).splitlines():
        pdf.set_x(pdf.l_margin)
        if not line.strip():
            pdf.ln(3)
        else:
            pdf.multi_cell(pdf.epw, 6, safe(line), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
