"""Text normalization used for matching (titles, companies, locations) and HTML cleanup."""

from __future__ import annotations

import html
import re
import unicodedata
from datetime import UTC, datetime, timedelta

from selectolax.lexbor import LexborHTMLParser as HTMLParser

_TR_MAP = str.maketrans(
    {
        "İ": "i",
        "I": "i",
        "ı": "i",
        "Ş": "s",
        "ş": "s",
        "Ğ": "g",
        "ğ": "g",
        "Ç": "c",
        "ç": "c",
        "Ö": "o",
        "ö": "o",
        "Ü": "u",
        "ü": "u",
        "Ø": "o",  # Danish: not decomposed by NFKD
        "ø": "o",
        "Æ": "ae",
        "æ": "ae",
    }
)


def fold(text: str | None) -> str:
    """Lowercase, strip accents (Turkish letters included) and collapse whitespace."""
    if not text:
        return ""
    t = text.translate(_TR_MAP)
    t = unicodedata.normalize("NFKD", t)
    t = "".join(ch for ch in t if not unicodedata.combining(ch))
    t = t.lower()
    return re.sub(r"\s+", " ", t).strip()


_GENDER = re.compile(
    r"\(\s*(?:[mfwvdxh]\s*/\s*){1,3}[mfwvdxh]\s*\)"  # (m/f/d), (m/v/x)
    r"|\b[mfwvd]\s*/\s*[mfwvd](?:\s*/\s*[mfwvdx])?\b"  # m/w/d without brackets
    r"|\((?:all genders|she/he/they|he/she/they|e/k)\)",
    re.IGNORECASE,
)


def norm_title(title: str) -> str:
    t = _GENDER.sub(" ", title or "")
    t = fold(t)
    t = re.sub(r"[^\w\s+#]", " ", t)  # keep c++ / c#
    return re.sub(r"\s+", " ", t).strip()


_LEGAL = re.compile(
    r"\b(b ?v|n ?v|bv|nv|a ?s|as|ltd|sti|inc|llc|gmbh|plc|ag|sa|srl|corp|corporation|company|co|"
    r"holding|holdings|group|groep|nederland|netherlands|europe|emea|turkiye|turkey|tic|san|ve)\b"
)


def norm_company(name: str) -> str:
    t = fold(name).replace("&", " and ")
    t = re.sub(r"[^\w\s]", " ", t)
    t = _LEGAL.sub(" ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t or fold(name)


def html_to_text(raw: str | None) -> str:
    """Convert (possibly entity-escaped) HTML into readable plain text with bullets."""
    if not raw:
        return ""
    s = raw
    if "&lt;" in s and "<" not in s:  # Greenhouse returns escaped HTML
        s = html.unescape(s)
    if "<" not in s:
        return clean_text(html.unescape(s))
    s = re.sub(r"(?i)<li[^>]*>", "\n• ", s)
    s = re.sub(r"(?i)<br\s*/?>", "\n", s)
    s = re.sub(r"(?i)</(p|div|h[1-6]|li|ul|ol|tr|section|table)>", "\n", s)
    tree = HTMLParser(s)
    for node in tree.css("script, style"):
        node.decompose()
    root = tree.body or tree.root
    text = root.text(separator="") if root is not None else ""
    return clean_text(text)


def clean_text(text: str) -> str:
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.splitlines()]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    return (cut[:space] if space > limit * 0.8 else cut) + " …"


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        v = value.strip().replace(" UTC", "+00:00").replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def parse_epoch_ms(value: int | float | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromtimestamp(float(value) / 1000, tz=UTC)
    except (TypeError, ValueError, OSError):
        return None


_REL = re.compile(
    r"(\d+)\+?\s*(minute|min|hour|hr|day|week|month|dakika|saat|gun|hafta|ay)s?\b", re.IGNORECASE
)


def parse_relative(text: str | None, now: datetime | None = None) -> datetime | None:
    """Parse '3 days ago', 'Posted 30+ Days Ago', 'Posted Today', '2 gün önce'."""
    if not text:
        return None
    now = now or datetime.now(UTC)
    t = fold(text)
    if "today" in t or "just now" in t or "bugun" in t or "simdi" in t:
        return now
    if "yesterday" in t or "dun" == t.strip():
        return now - timedelta(days=1)
    m = _REL.search(t)
    if not m:
        return None
    n = int(m.group(1))
    unit = m.group(2).lower()
    if unit in ("minute", "min", "dakika"):
        delta = timedelta(minutes=n)
    elif unit in ("hour", "hr", "saat"):
        delta = timedelta(hours=n)
    elif unit in ("day", "gun"):
        delta = timedelta(days=n)
    elif unit in ("week", "hafta"):
        delta = timedelta(weeks=n)
    else:
        delta = timedelta(days=30 * n)
    return now - delta
