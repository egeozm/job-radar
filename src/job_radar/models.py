"""Normalized data shared by every source and stage."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class Country(StrEnum):
    TR = "TR"
    NL = "NL"
    DK = "DK"
    ES = "ES"
    IT = "IT"
    BE = "BE"
    SE = "SE"

    @property
    def label(self) -> str:
        return COUNTRY_NAMES[self.value]

    @property
    def flag(self) -> str:
        return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in self.value)


COUNTRY_NAMES = {
    "TR": "Turkey",
    "NL": "Netherlands",
    "DK": "Denmark",
    "ES": "Spain",
    "IT": "Italy",
    "BE": "Belgium",
    "SE": "Sweden",
}


class LinkKind(StrEnum):
    """Where an apply link leads, best first (see apply_links.py)."""

    ATS_FORM = "ats_form"  # the company's own application form (Lever /apply, Ashby, Greenhouse...)
    COMPANY = "company"  # the company's own site / careers page
    LINKEDIN = "linkedin"
    AGGREGATOR = "aggregator"  # Indeed, Adzuna, Jooble, Kariyer.net, ...


class ApplyLink(BaseModel):
    url: str
    kind: LinkKind
    label: str = ""


class Job(BaseModel):
    source: str  # e.g. "greenhouse", "linkedin", "indeed"
    source_id: str  # unique within the source
    title: str
    company: str
    location: str = ""
    country: Country | None = None
    remote: bool = False
    url: str  # canonical posting URL
    description: str = ""  # plain text
    posted_at: datetime | None = None
    salary: str | None = None
    apply_links: list[ApplyLink] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)  # source-specific hints

    @property
    def uid(self) -> str:
        return make_uid(self.source, self.source_id)

    def age_hours(self, now: datetime | None = None) -> float | None:
        if not self.posted_at:
            return None
        now = now or datetime.now(UTC)
        posted = self.posted_at if self.posted_at.tzinfo else self.posted_at.replace(tzinfo=UTC)
        return max(0.0, (now - posted).total_seconds() / 3600)


def make_uid(source: str, source_id: str) -> str:
    return hashlib.sha1(f"{source}:{source_id}".encode()).hexdigest()[:16]


def utcnow() -> datetime:
    return datetime.now(UTC)
