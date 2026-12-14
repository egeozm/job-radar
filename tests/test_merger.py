"""Merging one vacancy that is listed several times under different titles."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from job_radar.filters import Candidate
from job_radar.llm.merger import Merger, lookalike, same_company
from job_radar.llm.schemas import SameVacancy
from job_radar.notify.messages import Match

from .conftest import NOW, make_assessment, make_job


def _match(i, title, score=70, company="Galileo Studio", location="Amsterdam"):
    url = f"https://nl.jooble.org/desc/{i}"
    job = make_job(source="jooble", source_id=str(i), title=title, company=company, url=url)
    job.location = location
    return Match(Candidate.of(job), make_assessment(), score)


class FakeClaude:
    settings = SimpleNamespace(score_model="m", score_effort="low")

    def __init__(self, same=True, confident=True, error=None):
        self.verdict = SameVacancy(evidence="x", same_vacancy=same, confident=confident)
        self.error, self.calls = error, 0

    async def parse(self, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        return self.verdict


def test_lookalike():
    assert same_company("imc", "imc trading") and not same_company("imc", "imcd")
    assert not same_company("", "")
    a = _match(1, "Junior AI Engineer").cand
    assert lookalike(a, _match(2, "Junior AI Engineer - Build Real-World AI Features").cand)
    assert not lookalike(a, a)
    assert not lookalike(a, _match(3, "Junior AI Engineer", company="Other").cand)
    assert not lookalike(a, _match(4, "Payroll Data Specialist").cand)


async def test_repeat_is_left_out_and_best_copy_kept():
    best = _match(1, "Junior AI Engineer", 73)
    repeat = _match(2, "Junior AI Engineer - Build AI Features", 70)
    other = _match(3, "Data Analyst", 60, company="Zeta")
    claude = FakeClaude()
    out = await Merger(claude).merge([best, repeat, other], [], NOW)
    assert out.kept == [best, other] and out.repeats == [(repeat, best.uid)]
    assert claude.calls == 1  # only lookalikes cost a request


async def test_repeat_of_a_job_sent_earlier():
    sent = _match(1, "Junior AI Engineer").cand
    again = _match(2, "Junior AI Engineer, Madrid")
    out = await Merger(FakeClaude()).merge([again], [sent], NOW)
    assert not out.kept and out.repeats == [(again, sent.job.uid)]


@pytest.mark.parametrize(
    "claude",
    [FakeClaude(same=False), FakeClaude(confident=False), FakeClaude(error=RuntimeError("down"))],
)
async def test_both_are_shown_when_unsure(claude):
    pair = [_match(1, "Junior AI Engineer"), _match(2, "Junior AI Engineer, Madrid")]
    out = await Merger(claude).merge(pair, [], NOW)
    assert out.kept == pair and not out.repeats
    assert bool(out.problem) == bool(claude.error)
