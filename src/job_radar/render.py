"""Cover letter PDF (fpdf2) with a Unicode font so Turkish characters render correctly."""

from __future__ import annotations

import os
import re
from datetime import datetime
from pathlib import Path

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from .config import Profile
from .models import Job
from .textutil import fold

FONT_CANDIDATES = [
    (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
    (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ),
    ("/Library/Fonts/Arial Unicode.ttf", "/Library/Fonts/Arial Unicode.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
]
TR_MONTHS = [
    "Ocak",
    "Şubat",
    "Mart",
    "Nisan",
    "Mayıs",
    "Haziran",
    "Temmuz",
    "Ağustos",
    "Eylül",
    "Ekim",
    "Kasım",
    "Aralık",
]


def find_fonts() -> tuple[str, str] | None:
    regular, bold = os.environ.get("JOB_RADAR_FONT_REGULAR"), os.environ.get("JOB_RADAR_FONT_BOLD")
    if regular and Path(regular).exists():
        return regular, bold if bold and Path(bold).exists() else regular
    for reg, bld in FONT_CANDIDATES:
        if Path(reg).exists():
            return reg, bld if Path(bld).exists() else reg
    return None


def safe_name(text: str, limit: int = 40) -> str:
    words = re.findall(r"[a-z0-9]+", fold(text))
    return "".join(w.capitalize() for w in words)[:limit] or "Job"


def letter_filename(job: Job) -> str:
    return f"CoverLetter_{safe_name(job.company, 30)}_{safe_name(job.title)}.pdf"


def _date_line(now: datetime, language: str) -> str:
    if language == "tr":
        return f"{now.day} {TR_MONTHS[now.month - 1]} {now.year}"
    return f"{now.day} {now:%B %Y}"


def _latin1(text: str) -> str:
    """Fallback when no Unicode font is available: transliterate to Latin-1."""
    table = str.maketrans(
        {
            "ğ": "g",
            "Ğ": "G",
            "ş": "s",
            "Ş": "S",
            "ı": "i",
            "İ": "I",
            "–": "-",
            "—": "-",
            "’": "'",
            "‘": "'",
            "“": '"',
            "”": '"',
            "…": "...",
            "·": "-",
            "•": "-",
        }
    )
    return text.translate(table).encode("latin-1", "replace").decode("latin-1")


def render_letter_pdf(
    text: str,
    profile: Profile,
    job: Job,
    out_dir: Path,
    language: str = "en",
    now: datetime | None = None,
) -> Path:
    now = now or datetime.now()
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / letter_filename(job)

    pdf = FPDF(format="A4")
    pdf.set_margins(22, 20, 22)
    pdf.set_auto_page_break(True, margin=18)
    pdf.add_page()
    fonts = find_fonts()
    if fonts:
        pdf.add_font("Body", "", fonts[0])
        pdf.add_font("Body", "B", fonts[1])
        family, clean = "Body", (lambda s: s)
    else:
        family, clean = "Helvetica", _latin1

    pdf.set_font(family, "B", 15)
    pdf.cell(0, 8, clean(profile.name or ""), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    contact = "  ·  ".join(
        x for x in (profile.email, profile.phone, profile.location, profile.linkedin) if x
    )
    if contact:
        pdf.set_font(family, "", 9)
        pdf.set_text_color(90, 90, 90)
        pdf.multi_cell(0, 5, clean(contact), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(6)
    pdf.set_text_color(0, 0, 0)
    pdf.set_font(family, "", 10.5)
    pdf.cell(0, 6, clean(_date_line(now, language)), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(2)
    pdf.set_font(family, "B", 10.5)
    pdf.multi_cell(0, 6, clean(f"{job.title} – {job.company}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(3)
    pdf.set_font(family, "", 10.5)
    for block in text.split("\n\n"):
        pdf.multi_cell(0, 5.6, clean(block.strip()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        pdf.ln(3)
    pdf.output(str(path))
    return path
