"""Merge one vacancy that a job board lists several times under different titles.

`filters.same_title` already merges near-identical titles for free. This step looks only at the few jobs
about to be sent: lookalikes at the same company are compared by Claude, which reads both texts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from rapidfuzz import fuzz

from ..apply_links import merge_links
from ..filters import Candidate
from ..notify.messages import Match
from .client import Claude
from .schemas import SameVacancy
from .scorer import render_job

PROMPT = Path(__file__).parent / "prompts" / "same_job.md"
MIN_TITLE_OVERLAP = 70  # shared words, 0-100: only decides which pairs are worth asking about
MAX_CHECKS_PER_JOB = 5
MAX_CHARS = 3000


def same_company(a: str, b: str) -> bool:
    """Equal, or one name continues the other: "imc" and "imc trading"."""
    if not a or not b:
        return False
    short, long = sorted((a, b), key=len)
    return short == long or long.startswith(short + " ")


def lookalike(a: Candidate, b: Candidate) -> bool:
    return (
        a.job.uid != b.job.uid
        and a.job.country == b.job.country
        and same_company(a.company_norm, b.company_norm)
        and fuzz.token_set_ratio(a.title_norm, b.title_norm) >= MIN_TITLE_OVERLAP
    )


@dataclass
class MergeResult:
    kept: list[Match] = field(default_factory=list)
    repeats: list[tuple[Match, str]] = field(default_factory=list)  # (repeat, uid of the kept job)
    problem: Exception | None = None


class Merger:
    def __init__(self, claude: Claude):
        self.claude = claude
        self.system = [{"type": "text", "text": PROMPT.read_text(encoding="utf-8")}]

    async def same(self, a: Candidate, b: Candidate, now: datetime) -> bool:
        verdict = await self.claude.parse(
            purpose="merge",
            model=self.claude.settings.score_model,
            effort=self.claude.settings.score_effort,
            system=self.system,
            user="\n\n".join(render_job(c, now, MAX_CHARS) for c in (a, b)),
            schema=SameVacancy,
            max_tokens=4000,
        )
        return verdict.same_vacancy and verdict.confident

    async def merge(
        self, matches: list[Match], sent: list[Candidate], now: datetime
    ) -> MergeResult:
        """`matches` best first, so the best-scored copy is kept; `sent` are jobs from earlier runs."""
        out = MergeResult()
        for m in matches:
            current = [(k.cand, k) for k in out.kept if lookalike(k.cand, m.cand)]
            earlier = [(c, None) for c in sent if lookalike(c, m.cand)]
            original: Candidate | None = None
            for other, kept in (current + earlier)[:MAX_CHECKS_PER_JOB]:
                try:
                    if not await self.same(other, m.cand, now):
                        continue
                except Exception as exc:  # can't tell: show both
                    out.problem = exc
                    break
                original = other
                if kept:
                    kept.cand.job.apply_links = merge_links(
                        kept.cand.job.apply_links, m.cand.job.apply_links
                    )
                break
            if original:
                out.repeats.append((m, original.job.uid))
            else:
                out.kept.append(m)
        return out
