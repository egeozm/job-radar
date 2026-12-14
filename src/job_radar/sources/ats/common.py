"""Helpers shared by the ATS adapters."""

from __future__ import annotations

from ...models import Country
from ...textutil import fold

_COUNTRY_NAMES = {
    "nl": Country.NL,
    "nld": Country.NL,
    "netherlands": Country.NL,
    "the netherlands": Country.NL,
    "nederland": Country.NL,
    "dk": Country.DK,
    "dnk": Country.DK,
    "denmark": Country.DK,
    "danmark": Country.DK,
    "es": Country.ES,
    "esp": Country.ES,
    "spain": Country.ES,
    "espana": Country.ES,
    "it": Country.IT,
    "ita": Country.IT,
    "italy": Country.IT,
    "italia": Country.IT,
    "be": Country.BE,
    "bel": Country.BE,
    "belgium": Country.BE,
    "belgie": Country.BE,
    "belgique": Country.BE,
    "se": Country.SE,
    "swe": Country.SE,
    "sweden": Country.SE,
    "sverige": Country.SE,
    "tr": Country.TR,
    "tur": Country.TR,
    "turkey": Country.TR,
    "turkiye": Country.TR,
    "republic of turkiye": Country.TR,
}


def country_from(value: str | None) -> Country | None:
    """Map an ISO code or country name to one of our countries (anything else -> None)."""
    if not value:
        return None
    return _COUNTRY_NAMES.get(fold(value))


def level_hint(text: str | None) -> str | None:
    """Coarse level from an ATS/board label: intern | junior | associate | senior | None."""
    t = fold(text)
    if not t:
        return None
    if any(w in t for w in ("intern", "stagiair", "staj", "working student", "werkstudent")):
        return "intern"
    if any(w in t for w in ("entry", "junior", "graduate", "new grad", "starter", "yeni mezun")):
        return "junior"
    if "associate" in t:
        return "associate"
    if any(w in t for w in ("mid", "senior", "director", "executive", "lead", "experienced")):
        return "senior"
    return None
