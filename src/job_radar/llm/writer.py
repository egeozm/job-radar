"""Cover letters with Claude, with a check that every claim is backed by a quote from the CV."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from rapidfuzz import fuzz

from ..config import Profile, Settings
from ..filters import Candidate
from ..models import Country
from ..textutil import fold
from .client import Claude
from .schemas import CoverLetter, JobAssessment
from .scorer import render_job

PROMPTS = Path(__file__).parent / "prompts"
LANGUAGE_NAMES = {"en": "English", "tr": "Turkish"}


@dataclass
class LetterResult:
    letter: CoverLetter
    text: str
    language: str
    unsupported: list[str]

    @property
    def flagged(self) -> bool:
        return bool(self.unsupported)


def letter_language(cand: Candidate, a: JobAssessment, settings: Settings) -> str:
    rules = settings.countries[cand.job.country] if cand.job.country else None
    if rules is None or rules.letter_language != "auto":
        return (rules.letter_language if rules else "en") or "en"
    return a.posting_language if a.posting_language in LANGUAGE_NAMES else "en"


def unsupported_claims(letter: CoverLetter, corpus: str) -> list[str]:
    """Claims whose quote cannot be found (fuzzily) in the candidate's CV/profile text."""
    bad = []
    for c in letter.claims:
        quote = fold(c.cv_quote)
        if len(quote) < 8:
            continue
        if fuzz.partial_ratio(quote, corpus) < 85:
            bad.append(c.claim)
    return bad


def render_text(letter: CoverLetter, name: str) -> str:
    body = "\n\n".join(p.strip() for p in letter.paragraphs if p.strip())
    return f"{letter.greeting.strip()}\n\n{body}\n\n{letter.closing.strip()}\n{name}".strip()


class LetterWriter:
    def __init__(self, claude: Claude, settings: Settings, profile: Profile):
        self.claude = claude
        self.settings = settings
        self.profile = profile
        self.corpus = fold(profile.cv_text + "\n" + profile.as_prompt_block())
        self.system = [
            {"type": "text", "text": (PROMPTS / "letter.md").read_text(encoding="utf-8")},
            {
                "type": "text",
                "text": profile.as_prompt_block(),
                "cache_control": {"type": "ephemeral"},
            },
        ]

    def _request(self, cand: Candidate, a: JobAssessment, language: str, now: datetime) -> str:
        practical = []
        if a.level == "intern" and self.profile.internship_availability:
            practical.append(f"Internship availability: {self.profile.internship_availability}")
        if a.level != "intern" and self.profile.junior_start_date:
            practical.append(f"Available to start: {self.profile.junior_start_date}")
        if cand.job.country == Country.NL and self.profile.needs_sponsorship_nl is not None:
            practical.append(
                "Work authorisation NL: needs sponsorship (do not mention unless the posting asks)"
                if self.profile.needs_sponsorship_nl
                else "Work authorisation NL: no sponsorship needed"
            )
        if self.profile.letter_tone:
            practical.append(f"Preferred tone: {self.profile.letter_tone}")
        assessment = (
            f"why it fits: {a.why}\nmatched skills: {', '.join(a.matched_skills)}\n"
            f"gaps: {', '.join(a.missing_skills) or 'none noted'}"
        )
        return (
            f"Write the cover letter in {LANGUAGE_NAMES[language]}.\n\n"
            f"{render_job(cand, now)}\n\n<assessment>\n{assessment}\n</assessment>\n\n"
            f"<practicalities>\n{chr(10).join(practical) or 'none given'}\n</practicalities>"
        )

    async def write(self, cand: Candidate, a: JobAssessment, now: datetime) -> LetterResult:
        language = letter_language(cand, a, self.settings)
        request = self._request(cand, a, language, now)
        kwargs = {
            "purpose": "letter",
            "model": self.settings.llm.letter_model,
            "effort": self.settings.llm.letter_effort,
            "system": self.system,
            "schema": CoverLetter,
            "max_tokens": 16000,
        }
        letter = await self.claude.parse(user=request, **kwargs)
        bad = unsupported_claims(letter, self.corpus)
        if bad:  # one retry, telling Claude exactly which claims were not backed by the CV
            retry = (
                request
                + "\n\nYour previous draft made claims whose quotes do not appear in the CV/profile:\n- "
                + "\n- ".join(bad)
                + "\nRewrite the letter without these claims, or quote the CV exactly."
            )
            letter = await self.claude.parse(user=retry, **kwargs)
            bad = unsupported_claims(letter, self.corpus)
        return LetterResult(letter, render_text(letter, self.profile.name), language, bad)
