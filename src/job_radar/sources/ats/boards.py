"""Public job-board APIs of applicant tracking systems (one function per ATS).

Each fetcher returns every open posting of one company; the pipeline filters by country/title.
"""

from __future__ import annotations

import asyncio
from urllib.parse import quote

import httpx

from ...config import Company
from ...http import bot_check, request
from ...models import ApplyLink, Job, LinkKind
from ...textutil import html_to_text, parse_epoch_ms, parse_iso, parse_relative
from .common import country_from, level_hint


class BoardNotFound(Exception):
    pass


class BotCheck(Exception):
    """The site asks visitors to prove they are human, so this tool stops there."""


def _raise_for(resp: httpx.Response, what: str) -> None:
    if resp.status_code == 404:
        raise BoardNotFound(f"{what} not found")
    resp.raise_for_status()


def _base_extra(company: Company, ats: str) -> dict:
    return {"ats": ats, "dream": company.dream}


# --- Greenhouse --------------------------------------------------------------

GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"


async def fetch_greenhouse(http: httpx.AsyncClient, company: Company) -> list[Job]:
    resp = await request(http, "GET", GREENHOUSE_URL.format(slug=company.slug))
    _raise_for(resp, f"greenhouse board '{company.slug}'")
    jobs = []
    for j in resp.json().get("jobs", []):
        url = (
            j.get("absolute_url")
            or f"https://job-boards.greenhouse.io/{company.slug}/jobs/{j['id']}"
        )
        offices = [o.get("location") or o.get("name") or "" for o in j.get("offices") or []]
        extra = _base_extra(company, "greenhouse") | {"location_hints": [o for o in offices if o]}
        jobs.append(
            Job(
                source="greenhouse",
                source_id=f"{company.slug}:{j['id']}",
                title=j.get("title", "").strip(),
                company=company.name,
                location=(j.get("location") or {}).get("name", ""),
                url=url,
                description=html_to_text(j.get("content")),
                posted_at=parse_iso(j.get("first_published") or j.get("updated_at")),
                apply_links=[ApplyLink(url=url, kind=LinkKind.ATS_FORM, label="Greenhouse")],
                extra=extra,
            )
        )
    return jobs


# --- Lever (global and EU instances) -----------------------------------------

LEVER_URLS = {
    "lever": "https://api.lever.co/v0/postings/{slug}?mode=json",
    "lever_eu": "https://api.eu.lever.co/v0/postings/{slug}?mode=json",
}


async def fetch_lever(http: httpx.AsyncClient, company: Company) -> list[Job]:
    ats = company.ats or "lever"
    resp = await request(http, "GET", LEVER_URLS[ats].format(slug=company.slug))
    _raise_for(resp, f"{ats} board '{company.slug}'")
    jobs = []
    for p in resp.json():
        cats = p.get("categories") or {}
        parts = [p.get("descriptionPlain") or html_to_text(p.get("description"))]
        for block in p.get("lists") or []:
            parts.append(f"{block.get('text', '')}\n{html_to_text(block.get('content'))}")
        parts.append(p.get("additionalPlain") or html_to_text(p.get("additional")))
        hosted = p.get("hostedUrl") or ""
        apply_url = p.get("applyUrl") or (hosted.rstrip("/") + "/apply" if hosted else hosted)
        extra = _base_extra(company, ats) | {
            "location_hints": cats.get("allLocations") or [],
            "commitment": cats.get("commitment"),
        }
        jobs.append(
            Job(
                source="lever",
                source_id=f"{company.slug}:{p['id']}",
                title=(p.get("text") or "").strip(),
                company=company.name,
                location=cats.get("location") or "",
                country=country_from(p.get("country")),
                remote=p.get("workplaceType") == "remote",
                url=hosted or apply_url,
                description="\n\n".join(x for x in parts if x).strip(),
                posted_at=parse_epoch_ms(p.get("createdAt")),
                apply_links=[ApplyLink(url=apply_url, kind=LinkKind.ATS_FORM, label="Lever")],
                extra=extra,
            )
        )
    return jobs


# --- Ashby --------------------------------------------------------------------

ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"


async def fetch_ashby(http: httpx.AsyncClient, company: Company) -> list[Job]:
    resp = await request(http, "GET", ASHBY_URL.format(slug=company.slug))
    _raise_for(resp, f"ashby board '{company.slug}'")
    jobs = []
    for p in resp.json().get("jobs", []):
        if p.get("isListed") is False:
            continue
        job_url = p.get("jobUrl") or f"https://jobs.ashbyhq.com/{company.slug}/{p['id']}"
        address = ((p.get("address") or {}).get("postalAddress")) or {}
        hints = [s.get("location", "") for s in p.get("secondaryLocations") or []]
        hints.append(address.get("addressCountry") or "")
        extra = _base_extra(company, "ashby") | {
            "location_hints": [h for h in hints if h],
            "employment_type": p.get("employmentType"),
        }
        jobs.append(
            Job(
                source="ashby",
                source_id=f"{company.slug}:{p['id']}",
                title=(p.get("title") or "").strip(),
                company=company.name,
                location=p.get("location") or "",
                country=country_from(address.get("addressCountry")),
                remote=bool(p.get("isRemote")),
                url=job_url,
                description=p.get("descriptionPlain") or html_to_text(p.get("descriptionHtml")),
                posted_at=parse_iso(p.get("publishedAt")),
                apply_links=[
                    ApplyLink(
                        url=p.get("applyUrl") or job_url.rstrip("/") + "/application",
                        kind=LinkKind.ATS_FORM,
                        label="Ashby",
                    )
                ],
                extra=extra,
            )
        )
    return jobs


# --- SmartRecruiters ------------------------------------------------------------

SR_LIST = "https://api.smartrecruiters.com/v1/companies/{slug}/postings"
SR_DETAIL = "https://api.smartrecruiters.com/v1/companies/{slug}/postings/{id}"


async def fetch_smartrecruiters(http: httpx.AsyncClient, company: Company) -> list[Job]:
    jobs: list[Job] = []
    # The postings API filters by lowercase ISO country code; big employers have thousands of postings.
    countries = [c.value.lower() for c in company.countries] or [None]
    for cc in countries:
        jobs += await _smartrecruiters_country(http, company, cc)
    return jobs


async def _smartrecruiters_country(
    http: httpx.AsyncClient, company: Company, country_code: str | None
) -> list[Job]:
    jobs: list[Job] = []
    offset = 0
    for _ in range(10):  # at most 1,000 postings per country
        params: dict[str, int | str] = {"limit": 100, "offset": offset}
        if country_code:
            params["country"] = country_code
        resp = await request(http, "GET", SR_LIST.format(slug=company.slug), params=params)
        _raise_for(resp, f"smartrecruiters company '{company.slug}'")
        data = resp.json()
        content = data.get("content") or []
        for p in content:
            loc = p.get("location") or {}
            public_url = f"https://jobs.smartrecruiters.com/{company.slug}/{p['id']}"
            location = ", ".join(
                x
                for x in (loc.get("city"), loc.get("region"), (loc.get("country") or "").upper())
                if x
            )
            extra = _base_extra(company, "smartrecruiters") | {
                "slug": company.slug,
                "posting_id": p["id"],
                "level_hint": level_hint((p.get("experienceLevel") or {}).get("label")),
                "needs_detail": True,
            }
            jobs.append(
                Job(
                    source="smartrecruiters",
                    source_id=f"{company.slug}:{p['id']}",
                    title=(p.get("name") or "").strip(),
                    company=company.name,
                    location=location,
                    country=country_from(loc.get("country")),
                    remote=bool(loc.get("remote")),
                    url=public_url,
                    posted_at=parse_iso(p.get("releasedDate")),
                    apply_links=[
                        ApplyLink(url=public_url, kind=LinkKind.ATS_FORM, label="SmartRecruiters")
                    ],
                    extra=extra,
                )
            )
        offset += len(content)
        if not content or offset >= int(data.get("totalFound") or 0):
            break
    return jobs


async def detail_smartrecruiters(http: httpx.AsyncClient, job: Job) -> None:
    slug, pid = job.extra["slug"], job.extra["posting_id"]
    resp = await request(http, "GET", SR_DETAIL.format(slug=slug, id=pid))
    resp.raise_for_status()
    data = resp.json()
    sections = ((data.get("jobAd") or {}).get("sections")) or {}
    parts = []
    for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
        sec = sections.get(key) or {}
        if sec.get("text"):
            parts.append(f"{sec.get('title', '')}\n{html_to_text(sec['text'])}".strip())
    job.description = "\n\n".join(parts)
    if data.get("applyUrl"):
        job.apply_links = [
            ApplyLink(url=data["applyUrl"], kind=LinkKind.ATS_FORM, label="SmartRecruiters")
        ]
    job.extra["needs_detail"] = False


# --- Recruitee -------------------------------------------------------------------

RECRUITEE_URL = "https://{slug}.recruitee.com/api/offers/"


async def fetch_recruitee(http: httpx.AsyncClient, company: Company) -> list[Job]:
    resp = await request(http, "GET", RECRUITEE_URL.format(slug=company.slug))
    _raise_for(resp, f"recruitee account '{company.slug}'")
    jobs = []
    for o in resp.json().get("offers", []):
        if o.get("status") not in (None, "published"):
            continue
        url = o.get("careers_url") or f"https://{company.slug}.recruitee.com/o/{o.get('slug')}"
        desc = "\n\n".join(
            x
            for x in (html_to_text(o.get("description")), html_to_text(o.get("requirements")))
            if x
        )
        extra = _base_extra(company, "recruitee") | {
            "level_hint": level_hint(o.get("experience_code") or o.get("experience")),
            "location_hints": [o.get("city") or "", o.get("country") or ""],
        }
        jobs.append(
            Job(
                source="recruitee",
                source_id=f"{company.slug}:{o['id']}",
                title=(o.get("title") or "").strip(),
                company=company.name,
                location=o.get("location") or o.get("city") or "",
                country=country_from(o.get("country_code") or o.get("country")),
                remote=bool(o.get("remote")),
                url=url,
                description=desc,
                posted_at=parse_iso(o.get("published_at") or o.get("created_at")),
                apply_links=[
                    ApplyLink(
                        url=o.get("careers_apply_url") or url,
                        kind=LinkKind.ATS_FORM,
                        label="Recruitee",
                    )
                ],
                extra=extra,
            )
        )
    return jobs


# --- Workable ---------------------------------------------------------------------

WORKABLE_URL = "https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"


async def fetch_workable(http: httpx.AsyncClient, company: Company) -> list[Job]:
    resp = await request(http, "GET", WORKABLE_URL.format(slug=company.slug))
    _raise_for(resp, f"workable account '{company.slug}'")
    jobs = []
    for p in resp.json().get("jobs", []):
        locs = p.get("locations") or []
        first = locs[0] if locs else {}
        url = p.get("url") or p.get("shortlink") or ""
        location = ", ".join(
            x
            for x in (p.get("city") or first.get("city"), p.get("country") or first.get("country"))
            if x
        )
        extra = _base_extra(company, "workable") | {
            "level_hint": level_hint(p.get("experience")),
            "location_hints": [f"{x.get('city', '')}, {x.get('country', '')}" for x in locs],
        }
        jobs.append(
            Job(
                source="workable",
                source_id=f"{company.slug}:{p.get('shortcode') or p.get('code')}",
                title=(p.get("title") or "").strip(),
                company=company.name,
                location=location,
                country=country_from(first.get("countryCode") or p.get("country")),
                remote=bool(p.get("telecommuting")),
                url=url,
                description=html_to_text(p.get("description")),
                posted_at=parse_iso(p.get("published_on") or p.get("created_at")),
                apply_links=[
                    ApplyLink(
                        url=p.get("application_url") or url,
                        kind=LinkKind.ATS_FORM,
                        label="Workable",
                    )
                ],
                extra=extra,
            )
        )
    return jobs


# --- Workday ------------------------------------------------------------------------

DEFAULT_WORKDAY_SEARCHES = [
    "data",
    "machine learning",
    "software",
    "artificial intelligence",
    "graduate",
]


WORKDAY_PAUSE = 1.0  # seconds between requests: Workday answers bursts with HTTP 429


def _workday_base(company: Company) -> tuple[str, str]:
    wd = company.workday
    assert wd is not None
    api = f"https://{wd.host}/wday/cxs/{wd.tenant}/{wd.site}"
    public = f"https://{wd.host}/{wd.site}"
    return api, public


async def fetch_workday(http: httpx.AsyncClient, company: Company) -> list[Job]:
    if not company.workday:
        raise BoardNotFound(f"{company.name}: workday board not configured")
    api, public = _workday_base(company)
    jobs: dict[str, Job] = {}
    for term in company.search or DEFAULT_WORKDAY_SEARCHES:
        for offset in (0, 20):
            resp = await request(
                http,
                "POST",
                f"{api}/jobs",
                json={"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term},
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            )
            if bot_check(resp):
                if jobs:
                    return list(jobs.values())  # keep what we have
                raise BotCheck("the site blocks automated visits")
            _raise_for(resp, f"workday board {company.workday.host}/{company.workday.site}")
            await asyncio.sleep(WORKDAY_PAUSE)
            data = resp.json()
            postings = data.get("jobPostings") or []
            for p in postings:
                path = p.get("externalPath")
                if not path or path in jobs:
                    continue
                url = public + path
                loc_text = p.get("locationsText") or ""
                pending = loc_text.lower().endswith(
                    "locations"
                )  # "3 Locations" -> resolve via detail
                jobs[path] = Job(
                    source="workday",
                    source_id=f"{company.workday.tenant}:{path}",
                    title=(p.get("title") or "").strip(),
                    company=company.name,
                    location="" if pending else loc_text,
                    url=url,
                    posted_at=parse_relative(p.get("postedOn")),
                    apply_links=[
                        ApplyLink(url=url + "/apply", kind=LinkKind.ATS_FORM, label="Workday")
                    ],
                    extra=_base_extra(company, "workday")
                    | {"api": api, "path": path, "needs_detail": True, "location_pending": pending},
                )
            if len(postings) < 20 or offset + 20 >= int(data.get("total") or 0):
                break
    return list(jobs.values())


async def detail_workday(http: httpx.AsyncClient, job: Job) -> None:
    resp = await request(
        http,
        "GET",
        job.extra["api"] + quote(job.extra["path"], safe="/%"),
        headers={"Accept": "application/json"},
    )
    resp.raise_for_status()
    info = resp.json().get("jobPostingInfo") or {}
    job.description = html_to_text(info.get("jobDescription"))
    locations = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
    if not job.location:
        job.location = " / ".join(x for x in locations if x)
    job.extra["location_hints"] = [x for x in locations if x]
    job.country = job.country or country_from((info.get("country") or {}).get("descriptor"))
    if info.get("externalUrl"):
        job.url = info["externalUrl"]
        job.apply_links = [
            ApplyLink(url=info["externalUrl"] + "/apply", kind=LinkKind.ATS_FORM, label="Workday")
        ]
    job.posted_at = job.posted_at or parse_relative(info.get("postedOn"))
    job.extra["needs_detail"] = False
    job.extra["location_pending"] = False


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "lever_eu": fetch_lever,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
    "recruitee": fetch_recruitee,
    "workable": fetch_workable,
    "workday": fetch_workday,
}

DETAILERS = {
    "smartrecruiters": detail_smartrecruiters,
    "workday": detail_workday,
}
