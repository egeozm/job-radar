from __future__ import annotations

import pytest

from job_radar.filters import (
    Candidate,
    Rules,
    dedupe_batch,
    detect_language,
    language_required,
    min_years_required,
)
from job_radar.models import ApplyLink, Country, LinkKind
from job_radar.textutil import fold, html_to_text, norm_company, norm_title

from .conftest import (
    DANISH_DESC,
    DUTCH_DESC,
    ENGLISH_DESC,
    ENGLISH_DESC_NO_YEARS,
    NOW,
    TURKISH_DESC,
    TURKISH_DESC_ISTANBUL,
    make_job,
)


def test_text_normalization():
    assert fold("İstanbul Yazılım Mühendisi") == "istanbul yazilim muhendisi"
    assert norm_title("Data Scientist (m/f/d)") == "data scientist"
    assert norm_title("Sr. ML Engineer – NLP") == "sr ml engineer nlp"
    assert norm_company("ASML Netherlands B.V.") == "asml"
    assert norm_company("Trendyol Teknoloji A.Ş.") == "trendyol teknoloji"
    assert "• Python" in html_to_text("&lt;ul&gt;&lt;li&gt;Python&lt;/li&gt;&lt;/ul&gt;")


@pytest.mark.parametrize(
    ("location", "expected"),
    [
        ("Amsterdam, North Holland, Netherlands", Country.NL),
        ("Copenhagen, Capital Region of Denmark, Denmark", Country.DK),
        ("København K", Country.DK),
        ("Madrid, Community of Madrid, Spain", Country.ES),
        ("Vimercate, LOM, IT", Country.IT),
        ("Mont-Saint-Guibert", Country.BE),
        ("Malmö, Skåne County", Country.SE),
        ("Remote, ES", Country.ES),
        ("Kgs. Lyngby", Country.DK),
        ("Eindhoven", Country.NL),
        ("İstanbul, Türkiye", Country.TR),
        ("Maslak, Istanbul", Country.TR),
        ("Berlin, Germany", None),
        ("Remote - EMEA", Country.TR),  # remote EMEA/worldwide counts as remote for Turkey
        ("Home based - EMEA", Country.TR),
        ("Remote, United States", None),
        ("Remote - Europe", None),
        ("London (EMEA HQ)", None),  # not remote
    ],
)
def test_resolve_country(settings, profile, location, expected):
    assert Rules(settings, profile).resolve_country(make_job(location=location)) == expected


@pytest.mark.parametrize(
    ("title", "location", "extra", "reason"),
    [
        ("Machine Learning Intern", "Amsterdam", {}, "title excluded"),
        ("Graduation Internship - Data Science", "Delft", {}, "title excluded"),
        ("Afstudeerstage Machine Learning", "Eindhoven", {}, "title excluded"),
        ("Junior Machine Learning Engineer", "Amsterdam", {}, None),
        ("Machine Learning Engineer", "Amsterdam", {}, None),
        ("Graduate Data Scientist", "Utrecht", {}, None),
        ("Software Engineer - New Grad (2027 Start)", "Amsterdam", {}, None),
        ("Data Science Traineeship", "Utrecht", {}, None),
        ("Yazılım Mühendisi", "Ankara", {}, None),  # city is checked once the text is in
        ("Senior Data Scientist", "Amsterdam", {}, "title excluded"),
        ("Medior Data Scientist", "Utrecht", {}, "title excluded"),
        ("Junior Data Analyst", "Copenhagen, Denmark", {}, None),
        ("Data Science Intern", "Aarhus", {}, "title excluded"),
        ("Stage Data Science", "Utrecht", {}, "title excluded"),
        ("Prácticas Data Analyst", "Madrid", {}, "title excluded"),
        ("Stagiaire AI Engineer", "Bruxelles", {}, "title excluded"),
        ("Working Student Software Engineering", "Stockholm", {}, "title excluded"),
        ("Software Engineer, Early Stage Startup", "Barcelona", {}, None),
        ("Junior Data Scientist", "Milano", {}, None),
        ("AI Engineer", "Gent", {}, None),
        ("Graduate Software Engineer", "Göteborg", {}, None),
        ("Senior Data Scientist", "København", {}, "title excluded"),
        ("Software Engineer II", "Amsterdam", {}, "title excluded"),
        ("Data Science Intern", "Istanbul", {}, "title excluded"),
        ("Stajyer Yazılım Mühendisi", "İstanbul", {}, "title excluded"),
        ("Business Developer", "Amsterdam", {}, "title excluded"),
        ("Account Manager", "Amsterdam", {}, "not a target role"),
        ("Junior Data Analyst", "Berlin, Germany", {}, "outside your countries"),
        ("Data Scientist", "Amsterdam", {"level_hint": "senior"}, "mid/senior"),
        ("Data Scientist", "Istanbul", {"level_hint": "intern"}, "internships not wanted in TR"),
    ],
)
def test_prefilter(settings, profile, title, location, extra, reason):
    cand = Candidate.of(make_job(title=title, location=location, extra=extra))
    got = Rules(settings, profile).prefilter(cand, NOW)
    if reason is None:
        assert got is None
    else:
        assert got is not None and reason in got


@pytest.mark.parametrize(
    ("location", "description", "reason"),
    [
        ("Amsterdam", ENGLISH_DESC, None),
        ("Utrecht", DUTCH_DESC, "posting in 'nl'"),
        (
            "Amsterdam",
            ENGLISH_DESC + " Fluency in Dutch and English is required.",
            "requires Dutch",
        ),
        ("Amsterdam", ENGLISH_DESC + " Dutch is a plus but not required.", None),
        (
            "Amsterdam",
            ENGLISH_DESC_NO_YEARS + " You have 3+ years of experience with Python.",
            "3+ years",
        ),
        ("Copenhagen", ENGLISH_DESC, None),
        ("Aarhus", DANISH_DESC, "posting in 'da'"),
        (
            "Copenhagen",
            ENGLISH_DESC + " You are fluent in Danish and English.",
            "requires Danish",
        ),
        ("Copenhagen", ENGLISH_DESC + " Danish is a plus.", None),
        ("İzmir, Türkiye", TURKISH_DESC, None),
        ("Bornova, İzmir", ENGLISH_DESC_NO_YEARS, None),
        ("Izmir", TURKISH_DESC + " En az 4 yıl deneyimli adaylar.", "4+ years"),
        ("Izmir", DUTCH_DESC, "posting in 'nl'"),
        ("İstanbul, Türkiye", TURKISH_DESC_ISTANBUL, "on-site in Istanbul"),
        ("Ankara", ENGLISH_DESC_NO_YEARS, "on-site in Ankara"),
        ("İstanbul (Remote)", TURKISH_DESC_ISTANBUL, None),
        ("Istanbul", ENGLISH_DESC_NO_YEARS + " This is a fully remote position.", None),
        ("Türkiye", TURKISH_DESC_ISTANBUL, None),  # city unclear: Claude decides
    ],
)
def test_content_filter_country_rules(settings, profile, location, description, reason):
    rules = Rules(settings, profile)
    title = "ML Engineer"
    cand = Candidate.of(make_job(title=title, location=location, description=description))
    assert rules.prefilter(cand, NOW) is None
    got = rules.content_filter(cand)
    if reason is None:
        assert got is None
    else:
        assert got is not None and reason in got


def test_heuristics():
    assert detect_language(DUTCH_DESC) == "nl"
    assert detect_language(TURKISH_DESC) == "tr"
    assert detect_language(ENGLISH_DESC) == "en"
    assert detect_language(DANISH_DESC) == "da"
    assert language_required("You speak Dutch fluently.", "dutch")
    assert language_required("Fluent in Spanish and English.", "spanish")
    assert language_required("Professional fluency: you speak French.", "french")
    assert language_required("Swedish is required.", "swedish")
    assert not language_required("We have a strong Italian presence.", "italian")
    assert not language_required("German is a plus.", "german")
    assert not language_required("We are a Dutch scale-up with an international team.", "dutch")
    assert not language_required("Nice to have: Dutch language skills.", "dutch")
    assert min_years_required("Minimum of 5 years' experience; 7 years is a plus") == 5
    assert min_years_required("Yeni mezun veya 0-2 yıl tecrübeli") == 0
    assert min_years_required("We are 10 years old") is None


def test_dedupe_prefers_company_board_and_merges_links(settings, profile):
    ats = Candidate.of(make_job())
    li = Candidate.of(
        make_job(
            source="linkedin",
            source_id="123456789",
            url="https://www.linkedin.com/jobs/view/123456789/",
            description="short",
            apply_links=[
                ApplyLink(
                    url="https://www.linkedin.com/jobs/view/123456789/", kind=LinkKind.LINKEDIN
                )
            ],
        )
    )
    other = Candidate.of(make_job(source_id="acme:2", title="Junior Data Analyst"))
    for c in (ats, li, other):
        Rules(settings, profile).prefilter(c, NOW)
    kept, dups = dedupe_batch([li, ats, other])
    assert len(kept) == 2 and len(dups) == 1
    winner = dups[0][1]
    assert winner.job.source == "greenhouse"
    assert {link.kind for link in winner.job.apply_links} == {LinkKind.ATS_FORM, LinkKind.LINKEDIN}


def test_prerank_rewards_skills_level_and_freshness(settings, profile):
    rules = Rules(settings, profile)
    good = Candidate.of(make_job())
    weak = Candidate.of(
        make_job(source_id="acme:3", title="Software Engineer", description="Java Spring " * 40)
    )
    for c in (good, weak):
        rules.prefilter(c, NOW)
    assert rules.prerank(good, NOW) > rules.prerank(weak, NOW)
