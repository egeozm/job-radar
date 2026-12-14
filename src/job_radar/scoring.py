"""Turn Claude's assessment into a final score, and apply the per-country hard rules (the gate)."""

from __future__ import annotations

from datetime import datetime

from .config import Profile, Settings
from .filters import OUTSIDE, Candidate, in_onsite_city
from .llm.schemas import JobAssessment
from .models import Country


def _clamp(x: float) -> int:
    return max(0, min(100, round(x)))


def final_score(
    a: JobAssessment, cand: Candidate, settings: Settings, profile: Profile, now: datetime
) -> tuple[int, list[str]]:
    w = settings.weights
    s = a.subscores
    base = (
        w.skills * _clamp(s.skills)
        + w.level * _clamp(s.level)
        + w.role * _clamp(s.role)
        + w.logistics * _clamp(s.logistics)
    )
    notes: list[str] = []
    if (
        cand.job.country == Country.NL
        and profile.needs_sponsorship_nl
        and cand.ind_sponsor is False
        and a.visa_sponsorship != "offered"
    ):
        base -= w.not_sponsor_penalty
        notes.append(f"−{w.not_sponsor_penalty} not an IND recognised sponsor")
    if cand.dream:
        base += w.dream_company_bonus
        notes.append(f"+{w.dream_company_bonus} dream company")
    age = cand.job.age_hours(now)
    if age is not None and age <= w.fresh_hours:
        base += w.fresh_bonus
        notes.append(f"+{w.fresh_bonus} posted <{w.fresh_hours}h ago")
    return _clamp(base), notes


PERMIT_FLAGS = {
    "offered": "✅ offers visa sponsorship",
    "not_offered": "⛔ no visa sponsorship",
    "not_mentioned": "⚠️ work permit needed, sponsorship not mentioned",
}


def permit_flag(a: JobAssessment, cand: Candidate, profile: Profile) -> str | None:
    """Danish jobs, if you need a permit there: what the posting says. Never changes the score."""
    if cand.job.country != Country.DK or not profile.needs_sponsorship_dk:
        return None
    return PERMIT_FLAGS[a.visa_sponsorship]


def gate(a: JobAssessment, cand: Candidate, settings: Settings) -> str | None:
    """Return why the job breaks the country rules (it is then never sent), or None."""
    country = cand.job.country
    if country is None:
        return OUTSIDE
    rules = settings.countries[country]
    if a.posting_language not in rules.languages:
        return f"posting language '{a.posting_language}' not wanted in {country.value}"
    if a.dutch_required and "dutch" in rules.reject_required_languages:
        return "requires Dutch"
    if a.danish_required and "danish" in rules.reject_required_languages:
        return "requires Danish"
    if a.years_required is not None and a.years_required > rules.max_years:
        return f"asks for {a.years_required}+ years"
    if a.level == "unknown":
        if a.subscores.level < 55:
            return "level not stated and does not look junior-friendly"
        cand.notes.append("level unclear")
    elif a.level not in rules.levels:
        return f"level '{a.level}' not wanted in {country.value}"
    remote = a.work_mode == "remote" or (a.work_mode == "unknown" and cand.job.remote)
    if rules.onsite_cities and not remote:
        if not in_onsite_city(rules, cand.job.location, a.office_city):
            where = a.office_city or cand.job.location or "city unclear"
            return f"{a.work_mode} in {where}, not {rules.onsite_cities[0]} or remote"
    return None
