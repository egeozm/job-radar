"""Source adapters against mocked HTTP responses shaped like the real APIs."""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
import respx

from job_radar.config import Company, Secrets, WorkdayBoard
from job_radar.models import Country, LinkKind
from job_radar.sources.apis import AdzunaSource, GoogleJobsSource, JoobleSource, KariyerApifySource
from job_radar.sources.ats.boards import (
    detail_smartrecruiters,
    detail_workday,
    fetch_ashby,
    fetch_greenhouse,
    fetch_lever,
    fetch_recruitee,
    fetch_smartrecruiters,
    fetch_workable,
    fetch_workday,
)
from job_radar.sources.base import SourceContext
from job_radar.sources.linkedin import parse_detail_html, parse_search_html

from .conftest import NOW

LINKEDIN_LIST = """
<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:4490000001">
  <a class="base-card__full-link" href="https://nl.linkedin.com/jobs/view/junior-ml-engineer-at-acme-4490000001?trk=x"></a>
  <h3 class="base-search-card__title">  Junior ML Engineer </h3>
  <h4 class="base-search-card__subtitle"><a>Acme</a></h4>
  <span class="job-search-card__location">Amsterdam, North Holland, Netherlands</span>
  <time class="job-search-card__listdate" datetime="2026-11-13">1 day ago</time>
</div></li>
<li><div class="base-card" data-entity-urn="urn:li:jobPosting:4490000002">
  <h3 class="base-search-card__title">Data Analyst</h3>
  <h4 class="base-search-card__subtitle"><a>Beta BV</a></h4>
  <span class="job-search-card__location">Utrecht, Netherlands</span>
</div></li>
"""

LINKEDIN_DETAIL = """
<div class="description__text"><div class="show-more-less-html__markup">
  <p>We build ML systems.</p><ul><li>Python</li><li>PyTorch</li></ul></div></div>
<ul class="description__job-criteria-list">
  <li class="description__job-criteria-item"><h3 class="description__job-criteria-subheader">Seniority level</h3>
  <span class="description__job-criteria-text">Entry level</span></li>
</ul>
<code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/4490000001?url=https%3A%2F%2Fjobs%2Elever%2Eco%2Facme%2F1%2Fapply&amp;urlHash=x"--></code>
"""


def test_linkedin_parsers():
    jobs = parse_search_html(LINKEDIN_LIST, Country.NL)
    assert [j.source_id for j in jobs] == ["4490000001", "4490000002"]
    assert jobs[0].title == "Junior ML Engineer" and jobs[0].company == "Acme"
    assert jobs[0].posted_at.year == 2026 and jobs[0].extra["needs_detail"]
    detail = parse_detail_html(LINKEDIN_DETAIL)
    assert "• Python" in detail["description"]
    assert detail["criteria"] == {"Seniority level": "Entry level"}
    assert detail["apply_url"] == "https://jobs.lever.co/acme/1/apply"


async def _client():
    return httpx.AsyncClient()


@respx.mock
async def test_greenhouse():
    respx.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true").respond(
        json={
            "jobs": [
                {
                    "id": 7,
                    "title": "Junior Data Scientist",
                    "location": {"name": "Amsterdam"},
                    "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/7",
                    "content": "&lt;p&gt;Hello &amp;amp; welcome&lt;/p&gt;",
                    "first_published": "2026-11-13T10:00:00Z",
                    "offices": [{"name": "Amsterdam"}],
                }
            ]
        }
    )
    async with httpx.AsyncClient() as http:
        jobs = await fetch_greenhouse(
            http, Company(name="Acme", ats="greenhouse", slug="acme", dream=True)
        )
    assert jobs[0].description == "Hello & welcome"
    assert jobs[0].apply_links[0].kind == LinkKind.ATS_FORM
    assert jobs[0].extra["dream"] is True


@respx.mock
async def test_lever_and_ashby():
    respx.get("https://api.eu.lever.co/v0/postings/acme?mode=json").respond(
        json=[
            {
                "id": "abc",
                "text": "Graduate Software Engineer",
                "categories": {"location": "Eindhoven"},
                "country": "NL",
                "createdAt": 1763020800000,
                "descriptionPlain": "Build things.",
                "lists": [{"text": "Requirements", "content": "<li>Python</li>"}],
                "hostedUrl": "https://jobs.eu.lever.co/acme/abc",
                "applyUrl": "https://jobs.eu.lever.co/acme/abc/apply",
                "workplaceType": "hybrid",
            }
        ]
    )
    respx.get(
        "https://api.ashbyhq.com/posting-api/job-board/acme?includeCompensation=true"
    ).respond(
        json={
            "jobs": [
                {
                    "id": "1",
                    "title": "AI Engineer",
                    "location": "Istanbul",
                    "isListed": True,
                    "publishedAt": "2026-11-12T08:00:00Z",
                    "descriptionPlain": "LLMs",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/1",
                    "applyUrl": "https://jobs.ashbyhq.com/acme/1/application",
                    "address": {"postalAddress": {"addressCountry": "Türkiye"}},
                },
                {"id": "2", "title": "Hidden", "isListed": False},
            ]
        }
    )
    async with httpx.AsyncClient() as http:
        lever = await fetch_lever(http, Company(name="Acme", ats="lever_eu", slug="acme"))
        ashby = await fetch_ashby(http, Company(name="Acme", ats="ashby", slug="acme"))
    assert lever[0].country == Country.NL and "• Python" in lever[0].description
    assert lever[0].apply_links[0].url.endswith("/apply")
    assert len(ashby) == 1 and ashby[0].country == Country.TR
    assert ashby[0].apply_links[0].url.endswith("/application")


@respx.mock
async def test_smartrecruiters_uses_country_filter_and_details():
    route = respx.get("https://api.smartrecruiters.com/v1/companies/Acme/postings").respond(
        json={
            "totalFound": 1,
            "content": [
                {
                    "id": "99",
                    "name": "Junior Data Analyst",
                    "releasedDate": "2026-11-12T08:00:00.000Z",
                    "location": {"city": "Istanbul", "country": "tr", "remote": False},
                    "experienceLevel": {"label": "Entry Level"},
                }
            ],
        }
    )
    respx.get("https://api.smartrecruiters.com/v1/companies/Acme/postings/99").respond(
        json={
            "applyUrl": "https://jobs.smartrecruiters.com/Acme/99-junior/apply",
            "jobAd": {
                "sections": {"jobDescription": {"title": "Job", "text": "<p>SQL and Python</p>"}}
            },
        }
    )
    async with httpx.AsyncClient() as http:
        jobs = await fetch_smartrecruiters(
            http, Company(name="Acme", ats="smartrecruiters", slug="Acme", countries=[Country.TR])
        )
        await detail_smartrecruiters(http, jobs[0])
    assert route.calls[0].request.url.params["country"] == "tr"
    assert jobs[0].extra["level_hint"] == "junior"
    assert "SQL and Python" in jobs[0].description
    assert jobs[0].apply_links[0].url.endswith("/apply")


@respx.mock
async def test_recruitee_and_workable():
    respx.get("https://acme.recruitee.com/api/offers/").respond(
        json={
            "offers": [
                {
                    "id": 5,
                    "title": "Machine Learning Intern",
                    "status": "published",
                    "location": "Amsterdam",
                    "country_code": "NL",
                    "description": "<p>Intern</p>",
                    "requirements": "<p>Python</p>",
                    "careers_url": "https://acme.recruitee.com/o/ml-intern",
                    "careers_apply_url": "https://acme.recruitee.com/o/ml-intern/c/new",
                    "published_at": "2026-11-10 09:00:00 UTC",
                }
            ]
        }
    )
    respx.get("https://apply.workable.com/api/v1/widget/accounts/acme?details=true").respond(
        json={
            "jobs": [
                {
                    "title": "Backend Developer",
                    "shortcode": "AB12",
                    "country": "Turkey",
                    "city": "Istanbul",
                    "url": "https://apply.workable.com/j/AB12",
                    "application_url": "https://apply.workable.com/j/AB12/apply",
                    "published_on": "2026-11-11",
                    "description": "<p>Go and Python</p>",
                    "locations": [{"countryCode": "TR", "city": "Istanbul", "country": "Turkey"}],
                }
            ]
        }
    )
    async with httpx.AsyncClient() as http:
        rec = await fetch_recruitee(http, Company(name="Acme", ats="recruitee", slug="acme"))
        wk = await fetch_workable(http, Company(name="Acme", ats="workable", slug="acme"))
    assert rec[0].country == Country.NL and rec[0].posted_at.day == 10
    assert rec[0].apply_links[0].url.endswith("/c/new")
    assert wk[0].country == Country.TR and wk[0].apply_links[0].url.endswith("/apply")


@respx.mock
async def test_workday_pending_location_resolved_by_detail():
    respx.post("https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/jobs").respond(
        json={
            "total": 1,
            "jobPostings": [
                {
                    "title": "Graduate Data Scientist",
                    "externalPath": "/job/Eindhoven/Graduate-DS_R1",
                    "locationsText": "2 Locations",
                    "postedOn": "Posted 2 Days Ago",
                }
            ],
        }
    )
    respx.get(
        "https://acme.wd3.myworkdayjobs.com/wday/cxs/acme/careers/job/Eindhoven/Graduate-DS_R1"
    ).respond(
        json={
            "jobPostingInfo": {
                "jobDescription": "<p>Python</p>",
                "location": "Eindhoven",
                "additionalLocations": ["Amsterdam"],
                "country": {"descriptor": "Netherlands"},
                "externalUrl": "https://acme.wd3.myworkdayjobs.com/careers/job/Eindhoven/Graduate-DS_R1",
            }
        }
    )
    company = Company(
        name="Acme",
        ats="workday",
        search=["data"],
        workday=WorkdayBoard(host="acme.wd3.myworkdayjobs.com", tenant="acme", site="careers"),
    )
    async with httpx.AsyncClient() as http:
        jobs = await fetch_workday(http, company)
        assert jobs[0].extra["location_pending"] and jobs[0].location == ""
        await detail_workday(http, jobs[0])
    assert jobs[0].country == Country.NL and "Eindhoven" in jobs[0].location
    assert jobs[0].apply_links[0].url.endswith("Graduate-DS_R1/apply")


def _ctx(settings, http, **secrets):
    return SourceContext(
        settings, Secrets(**secrets), http, since=NOW - timedelta(hours=14), now=NOW
    )


@respx.mock
async def test_api_sources(settings):
    settings.sources["adzuna"].model_extra["delay_seconds"] = 0
    respx.get(url__regex=r"https://api\.adzuna\.com/v1/api/jobs/(es|it|be)/.*").respond(
        json={"results": []}
    )
    respx.get(url__startswith="https://api.adzuna.com/v1/api/jobs/nl/search/1").respond(
        json={
            "results": [
                {
                    "id": 1,
                    "title": "Junior <strong>Data</strong> Analyst",
                    "company": {"display_name": "Gamma"},
                    "location": {"display_name": "Rotterdam"},
                    "description": "snippet",
                    "created": "2026-11-13T09:00:00Z",
                    "redirect_url": "https://www.adzuna.nl/land/ad/1",
                }
            ]
        }
    )
    respx.post(url__regex=r"https://tr\.jooble\.org/api/.*").respond(
        json={
            "jobs": [
                {
                    "id": 77,
                    "title": "Python Developer",
                    "company": "Delta",
                    "location": "İstanbul",
                    "snippet": "snippet",
                    "link": "https://jooble.org/desc/77",
                    "updated": "2026-11-14T03:00:00",
                }
            ]
        }
    )
    respx.get("https://serpapi.com/account.json").respond(json={"total_searches_left": 100})
    respx.get(url__startswith="https://serpapi.com/search.json").respond(
        json={
            "jobs_results": [
                {
                    "title": "AI Engineer",
                    "company_name": "Epsilon",
                    "location": "Amsterdam, Netherlands",
                    "description": "Full text",
                    "job_id": "abc",
                    "detected_extensions": {"posted_at": "2 days ago"},
                    "apply_options": [
                        {"title": "LinkedIn", "link": "https://www.linkedin.com/jobs/view/1"},
                        {"title": "Epsilon", "link": "https://jobs.lever.co/epsilon/1"},
                    ],
                }
            ]
        }
    )
    respx.post(url__startswith="https://api.apify.com/v2/acts/").respond(
        json=[
            {
                "url": "https://www.kariyer.net/is-ilani/x-123",
                "title": "Junior Yazılım Geliştirici",
                "company": "Zeta",
                "location": "İstanbul",
                "publishDate": "2026-11-13T00:00:00Z",
                "descriptionText": "Python",
            }
        ]
    )
    async with httpx.AsyncClient() as http:
        adz = await AdzunaSource().fetch(
            _ctx(settings, http, adzuna_app_id="i", adzuna_app_key="k")
        )
        joo = await JoobleSource().fetch(_ctx(settings, http, jooble_key_tr="k"))
        goo = await GoogleJobsSource().fetch(_ctx(settings, http, serpapi_key="k"))
        kar = await KariyerApifySource().fetch(_ctx(settings, http, apify_token="t"))
    assert (
        adz[0].title == "Junior Data Analyst"
        and adz[0].country == Country.NL
        and adz[0].extra["snippet"]
    )
    assert joo[0].country == Country.TR
    assert goo[0].apply_links[0].kind == LinkKind.ATS_FORM  # company form beats LinkedIn
    assert kar[0].country == Country.TR and kar[0].source == "kariyer"
    apify_call = respx.calls[-1].request
    assert apify_call.headers["Authorization"] == "Bearer t" and "token" not in str(apify_call.url)


async def test_quota_sources_can_run_less_often(settings, db):
    from datetime import timedelta

    from job_radar.config import Secrets
    from job_radar.sources.base import Source, SourceContext, run_source

    class Paid(Source):
        name = "kariyer_apify"

        async def fetch(self, ctx):
            return []

    def ctx(now):
        return SourceContext(settings, Secrets(), None, now - timedelta(hours=4), now, db=db)

    assert settings.source("kariyer_apify").opt("min_hours_between_runs") == 11
    first = await run_source(Paid(), ctx(NOW), 10)
    assert first.skipped is None
    soon = await run_source(Paid(), ctx(NOW + timedelta(hours=4)), 10)
    assert soon.skipped and "runs every 11h" in soon.skipped
    later = await run_source(Paid(), ctx(NOW + timedelta(hours=12)), 10)
    assert later.skipped is None


@respx.mock
async def test_linkedin_turns_and_windows(settings, db, monkeypatch):
    """Countries take turns; a rate-limited run continues next time, looking back far enough."""
    from job_radar.sources import linkedin

    async def no_sleep(_):
        return None

    monkeypatch.setattr(linkedin.asyncio, "sleep", no_sleep)
    route = respx.get(url__startswith=linkedin.SEARCH_URL)
    route.side_effect = [httpx.Response(200, text="")] * 3 + [httpx.Response(429)] * 4
    async with httpx.AsyncClient() as http:
        ctx = _ctx(settings, http)
        ctx.db = db
        await linkedin.LinkedInSource().fetch(ctx)
        first = [dict(c.request.url.params) for c in route.calls]
        assert len({p["location"] for p in first[:4]}) == 4  # a different country each time
        assert all(p["f_E"] == "2" for p in first)  # entry level only, no internships
        assert first[0]["f_TPR"] == f"r{settings.first_run_lookback_hours * 3600}"

        route.side_effect = None
        route.respond(text="")
        await linkedin.LinkedInSource().fetch(ctx)
    second = [dict(c.request.url.params) for c in route.calls][len(first) :]
    assert len(second) == 24  # 6 countries × 3 role groups + Turkey 2 × 3
    assert second[0]["location"] == first[-1]["location"]  # starts where the last run was stopped
    assert second[0]["f_TPR"] == f"r{settings.first_run_lookback_hours * 3600}"
    done = [p for p in second if p["keywords"] == first[0]["keywords"]]
    assert any(p["f_TPR"] == f"r{14 * 3600}" for p in done)


@respx.mock
async def test_workday_stops_at_bot_check(settings):
    from job_radar.config import WorkdayBoard
    from job_radar.sources.ats import ATSSource

    route = respx.post(url__regex=r"https://.*myworkdayjobs\.com/.*").respond(
        429, headers={"cf-mitigated": "challenge"}
    )
    boards = [
        Company(
            name=n,
            ats="workday",
            workday=WorkdayBoard(host=f"{n}.myworkdayjobs.com", tenant=n, site="x"),
        )
        for n in ("one", "two")
    ]
    source = ATSSource()
    async with httpx.AsyncClient() as http:
        ctx = _ctx(settings, http)
        ctx.companies = boards
        assert await source.fetch(ctx) == []
    assert route.call_count == 1  # no retries, and the second board isn't tried
    assert source.warnings == ["Workday blocks automated visits, skipped: one, two"]


@respx.mock
async def test_platsbanken(settings, db):
    from job_radar.sources.platsbanken import SEARCH_URL, PlatsbankenSource

    def ad(i, **kw):
        return {
            "id": i,
            "webpage_url": f"https://arbetsformedlingen.se/platsbanken/annonser/{i}",
            "headline": "Junior Data Analyst",
            "description": {"text": "Work with Python and SQL."},
            "employer": {"name": "Acme AB"},
            "application_details": {"url": None},
            "experience_required": False,
            "must_have": {"languages": [{"label": "Engelska"}]},
            "workplace_address": {
                "municipality": "Malmö",
                "region": "Skåne län",
                "country": "Sverige",
            },
            "publication_date": "2026-11-13T10:00:00",
        } | kw

    ads = [
        ad(1, application_details={"url": "https://acme.teamtailor.com/jobs/1"}),
        ad(2),
        ad(3, workplace_address={"municipality": None, "region": None, "country": "Norge"}),
        ad(4, removed=True),
    ]
    route = respx.get(url__startswith=SEARCH_URL).respond(json={"hits": ads})
    async with httpx.AsyncClient() as http:
        ctx = _ctx(settings, http)
        ctx.db = db
        jobs = {j.source_id: j for j in await PlatsbankenSource().fetch(ctx)}
        assert route.calls[0].request.url.params["published-after"] == str(14 * 24 * 60)
        db.meta_set("last_fetch:platsbanken", (NOW - timedelta(hours=24)).isoformat())
        await PlatsbankenSource().fetch(ctx)
        assert route.calls[-1].request.url.params["published-after"] == str(26 * 60)

        assert set(jobs) == {"1", "2", "3"}
        assert jobs["1"].country == Country.SE and jobs["1"].location.startswith("Malmö")
        assert jobs["1"].apply_links[0].kind == LinkKind.ATS_FORM
        assert jobs["2"].apply_links[0].label == "Platsbanken"
        assert jobs["1"].posted_at.utcoffset() == timedelta(hours=1)  # Swedish winter time
        assert jobs["1"].extra["criteria"]["Work experience required"] == "no"
        assert jobs["3"].country is None  # abroad: the location filter decides

        route.respond(503)
        with pytest.raises(RuntimeError):
            await PlatsbankenSource().fetch(ctx)
