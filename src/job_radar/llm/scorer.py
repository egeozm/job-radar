"""Relevance scoring with Claude: one structured assessment per job, profile block prompt-cached."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from ..config import Profile, Settings
from ..filters import Candidate
from ..models import Country
from ..textutil import truncate
from .client import Claude
from .schemas import JobAssessment

PROMPTS = Path(__file__).parent / "prompts"
LEVEL_NAMES = {"intern": "internships", "junior": "junior/graduate roles"}
LANG_NAMES = {"en": "English", "tr": "Turkish", "nl": "Dutch", "da": "Danish"}


def targets_text(settings: Settings) -> str:
    roles = ", ".join(r.label for r in settings.roles)
    lines = [f"- Role families: {roles}."]
    for country, rules in settings.countries.items():
        name = "the Netherlands" if country == Country.NL else country.label
        levels = " or ".join(LEVEL_NAMES.get(level, level) for level in rules.levels)
        langs = " or ".join(LANG_NAMES.get(lang, lang) for lang in rules.languages)
        barred = " or ".join(x.title() for x in rules.reject_required_languages)
        barred = f"; {barred} must not be required" if barred else ""
        where = (
            f"; on-site/hybrid only in {rules.onsite_cities[0]}, elsewhere fully remote only"
            if rules.onsite_cities
            else ""
        )
        lines.append(
            f"- In {name}: {levels}{where}; postings in {langs}{barred}; at most {rules.max_years} years of experience asked."
        )
    return "\n".join(lines)


def calibration_text(rows: list) -> str:
    if not rows:
        return ""
    icons = {"like": "👍 liked", "dislike": "👎 disliked", "applied": "✅ applied to"}
    lines = []
    for r in rows:
        why = ""
        if r["assessment_json"]:
            try:
                why = json.loads(r["assessment_json"]).get("why", "")
            except ValueError:
                why = ""
        lines.append(
            f'- {icons.get(r["action"], r["action"])}: "{r["title"]}" at {r["company"]} ({r["country"]}). {why}'
        )
    return (
        "\n\n<candidate_feedback>\nRecent reactions to jobs the tool sent. Use them to calibrate the role/domain "
        "preferences; they are signals, not rules.\n" + "\n".join(lines) + "\n</candidate_feedback>"
    )


def render_job(cand: Candidate, now: datetime, max_chars: int = 7000) -> str:
    job = cand.job
    age = job.age_hours(now)
    posted = (
        f"{job.posted_at:%Y-%m-%d} ({age / 24:.0f} days ago)"
        if job.posted_at and age is not None
        else "unknown"
    )
    lines = [
        "<job>",
        f"country: {job.country.value if job.country else 'unknown'}",
        f"title: {job.title}",
        f"company: {job.company}",
        f"location: {job.location or 'unknown'}{' (remote)' if job.remote else ''}",
        f"posted: {posted}",
        f"source: {job.source}",
    ]
    criteria = job.extra.get("criteria")
    if criteria:
        lines.append("board labels: " + "; ".join(f"{k}: {v}" for k, v in criteria.items()))
    if job.salary:
        lines.append(f"salary: {job.salary}")
    if job.country == Country.NL and cand.ind_sponsor is not None:
        lines.append(f"IND recognised sponsor: {'yes' if cand.ind_sponsor else 'no'}")
    lines += [
        "description:",
        truncate(job.description or "(no description available)", max_chars),
        "</job>",
    ]
    return "\n".join(lines)


class Scorer:
    def __init__(
        self,
        claude: Claude,
        settings: Settings,
        profile: Profile,
        feedback_rows: list | None = None,
    ):
        self.claude = claude
        self.settings = settings
        rubric = (
            (PROMPTS / "score.md")
            .read_text(encoding="utf-8")
            .replace("{targets}", targets_text(settings))
        )
        self.system = [
            {"type": "text", "text": rubric},
            {
                "type": "text",
                "text": profile.as_prompt_block() + calibration_text(feedback_rows or []),
                "cache_control": {"type": "ephemeral"},
            },
        ]

    async def assess(self, cand: Candidate, now: datetime) -> JobAssessment:
        return await self.claude.parse(
            purpose="score",
            model=self.settings.llm.score_model,
            effort=self.settings.llm.score_effort,
            system=self.system,
            user=render_job(cand, now),
            schema=JobAssessment,
            max_tokens=8000,
        )
