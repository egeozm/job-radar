from __future__ import annotations

import pytest

from job_radar.apply_links import best_apply_link, classify_url
from job_radar.filters import Candidate
from job_radar.llm.schemas import Claim, CoverLetter, SubScores
from job_radar.llm.writer import letter_language, render_text, unsupported_claims
from job_radar.models import ApplyLink, Country, LinkKind
from job_radar.notify.messages import Match, card_html, digest_html
from job_radar.scoring import final_score, gate, permit_flag
from job_radar.textutil import fold

from .conftest import NOW, make_assessment, make_job


@pytest.mark.parametrize(
    ("url", "kind"),
    [
        ("https://jobs.lever.co/acme/123/apply", LinkKind.ATS_FORM),
        ("https://philips.wd3.myworkdayjobs.com/jobs-and-careers/job/x/apply", LinkKind.ATS_FORM),
        ("https://www.linkedin.com/jobs/view/1/", LinkKind.LINKEDIN),
        ("https://nl.indeed.com/viewjob?jk=1", LinkKind.AGGREGATOR),
        ("https://www.kariyer.net/is-ilani/x", LinkKind.AGGREGATOR),
        ("https://careers.acme.com/jobs/42", LinkKind.COMPANY),
    ],
)
def test_classify_url(url, kind):
    assert classify_url(url) == kind


def test_quick_apply_prefers_company_form():
    job = make_job(
        apply_links=[
            ApplyLink(url="https://nl.indeed.com/viewjob?jk=1", kind=LinkKind.AGGREGATOR),
            ApplyLink(url="https://www.linkedin.com/jobs/view/1/", kind=LinkKind.LINKEDIN),
            ApplyLink(url="https://jobs.lever.co/acme/1/apply", kind=LinkKind.ATS_FORM),
        ]
    )
    assert best_apply_link(job).url == "https://jobs.lever.co/acme/1/apply"
    assert best_apply_link(make_job(apply_links=[])).url == make_job().url


def _cand(**kw) -> Candidate:
    cand = Candidate.of(make_job(**kw))
    cand.job.country = cand.job.country or (
        Country.TR
        if any(x in fold(cand.job.location) for x in ("istanbul", "izmir", "turkiye"))
        else Country.DK
        if "copenhagen" in fold(cand.job.location)
        else Country.NL
    )
    return cand


def test_final_score_weights_and_adjustments(settings, profile):
    a = make_assessment(subscores=SubScores(skills=80, level=80, role=80, logistics=80))
    cand = _cand(posted_at=NOW.replace(year=2025))  # old posting: no freshness bonus
    score, notes = final_score(a, cand, settings, profile, NOW)
    assert score == 80 and notes == []

    cand.ind_sponsor = False  # profile needs sponsorship in NL
    score, notes = final_score(a, cand, settings, profile, NOW)
    assert score == 65 and "IND" in notes[0]

    fresh_dream = _cand()
    fresh_dream.dream = True
    score, _ = final_score(a, fresh_dream, settings, profile, NOW)
    assert score == 80 + 5 + 3


@pytest.mark.parametrize(
    ("location", "assessment", "reason"),
    [
        ("Amsterdam", {}, None),
        ("Amsterdam", {"level": "junior"}, None),
        ("Copenhagen", {"level": "junior"}, None),
        ("Copenhagen", {"level": "intern"}, "level 'intern'"),
        ("Amsterdam", {"level": "intern"}, "level 'intern'"),
        ("Izmir", {"level": "junior", "required_languages": ["turkish"]}, None),
        ("Copenhagen", {"posting_language": "da"}, "posting language"),
        ("Copenhagen", {"required_languages": ["english", "Danish"]}, "requires Danish"),
        ("Izmir", {"level": "intern"}, "level 'intern'"),
        ("Izmir", {"level": "junior", "posting_language": "tr"}, None),
        ("Istanbul", {"level": "junior"}, "hybrid in Istanbul"),
        ("Istanbul", {"level": "junior", "work_mode": "onsite"}, "not Izmir or remote"),
        ("Istanbul", {"level": "junior", "work_mode": "remote"}, None),
        ("Türkiye", {"level": "junior", "office_city": "İzmir"}, None),
        ("Türkiye", {"level": "junior", "work_mode": "unknown"}, "not Izmir or remote"),
        ("Amsterdam", {"posting_language": "tr"}, "posting language"),
        ("Amsterdam", {"level": "medior"}, "level 'medior'"),
        ("Amsterdam", {"required_languages": ["dutch"]}, "requires Dutch"),
        ("Izmir", {"level": "junior", "years_required": 3}, "3+ years"),
        (
            "Amsterdam",
            {
                "level": "unknown",
                "subscores": SubScores(skills=80, level=40, role=80, logistics=80),
            },
            "not stated",
        ),
        ("Amsterdam", {"level": "unknown"}, None),
    ],
)
def test_country_gate(settings, location, assessment, reason):
    got = gate(make_assessment(**assessment), _cand(location=location), settings)
    if reason is None:
        assert got is None
    else:
        assert got is not None and reason in got


def test_letter_language_and_claim_check(settings, profile):
    nl = _cand(location="Amsterdam")
    tr = _cand(location="Istanbul")
    assert letter_language(nl, make_assessment(posting_language="en"), settings) == "en"
    assert letter_language(tr, make_assessment(posting_language="tr"), settings) == "tr"
    assert letter_language(tr, make_assessment(posting_language="en"), settings) == "en"

    letter = CoverLetter(
        language="en",
        greeting="Dear Hiring Team at Acme,",
        paragraphs=["P1.", "P2."],
        closing="Kind regards,",
        claims=[
            Claim(
                claim="Built a sentiment model",
                cv_quote="transformer-based sentiment classifier in PyTorch reaching 91% F1",
            ),
            Claim(claim="Led a team of 10", cv_quote="Led a team of ten engineers at Google"),
        ],
        cv_tips=["Move the PyTorch project up"],
    )
    bad = unsupported_claims(letter, fold(profile.cv_text))
    assert bad == ["Led a team of 10"]
    assert render_text(letter, "Test Candidate").endswith("Kind regards,\nTest Candidate")


@pytest.mark.parametrize(
    ("location", "needs", "visa", "expected"),
    [
        ("Copenhagen", True, "offered", "✅ offers"),
        ("Copenhagen", True, "not_offered", "⛔ no visa"),
        ("Copenhagen", True, "not_mentioned", "not mentioned"),
        ("Copenhagen", None, "not_offered", None),
        ("Amsterdam", True, "not_offered", None),
    ],
)
def test_danish_permit_flag(profile, location, needs, visa, expected):
    profile.needs_permit_in = [Country.DK, Country.SE] if needs else []
    a, cand = make_assessment(visa_sponsorship=visa), _cand(location=location)
    flag = permit_flag(a, cand, profile)
    if expected is None:
        assert flag is None
        return
    assert expected in flag
    m = Match(cand, a, 80, permit=flag)
    assert flag in card_html(m, NOW) and flag in digest_html([m], NOW)
    assert "needs_permit_in" not in profile.as_prompt_block()
