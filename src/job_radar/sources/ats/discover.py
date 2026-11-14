"""Find which ATS an employer uses: scan its careers page for board links, then probe slug guesses."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass

import httpx

from ...config import Company, WorkdayBoard
from ...http import request, short_error
from ...textutil import fold

PROBE_ORDER = [
    "greenhouse",
    "lever",
    "lever_eu",
    "ashby",
    "smartrecruiters",
    "recruitee",
    "workable",
]

LINK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("greenhouse", re.compile(r"greenhouse\.io/embed/job_board(?:/js)?\?for=([A-Za-z0-9_-]+)")),
    ("greenhouse", re.compile(r"(?:boards|job-boards)\.greenhouse\.io/([A-Za-z0-9_-]+)")),
    ("lever_eu", re.compile(r"jobs\.eu\.lever\.co/([A-Za-z0-9_.-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("smartrecruiters", re.compile(r"(?:careers|jobs)\.smartrecruiters\.com/([A-Za-z0-9_-]+)")),
    ("recruitee", re.compile(r"//([a-z0-9-]+)\.recruitee\.com")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)")),
]
WORKDAY_RE = re.compile(
    r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)"
)
_IGNORE_SLUGS = {"embed", "js", "jobs", "job", "api", "v1", "apply", "o", "www", "careers"}


@dataclass
class Discovery:
    company: Company
    found: bool
    jobs: int = 0
    note: str = ""


def slug_candidates(company: Company) -> list[str]:
    words = re.findall(r"[a-z0-9]+", fold(company.name))
    cands = [company.slug] if company.slug else []
    if words:
        cands += ["".join(words), "-".join(words), words[0]]
        if words[-1] in {"com", "nl", "io", "app", "co", "ai"} and len(words) > 1:
            cands.append("".join(words[:-1]))
    seen: list[str] = []
    for c in cands:
        if c and c not in seen and len(c) >= 2:
            seen.append(c)
    return seen


async def probe(http: httpx.AsyncClient, ats: str, slug: str) -> int | None:
    """Return the number of open jobs if `slug` is a live board on `ats`, else None."""
    try:
        if ats == "greenhouse":
            r = await request(
                http, "GET", f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", retries=1
            )
            return len(r.json().get("jobs", [])) if r.status_code == 200 else None
        if ats in ("lever", "lever_eu"):
            host = "api.eu.lever.co" if ats == "lever_eu" else "api.lever.co"
            r = await request(
                http, "GET", f"https://{host}/v0/postings/{slug}?mode=json", retries=1
            )
            return len(r.json()) if r.status_code == 200 and isinstance(r.json(), list) else None
        if ats == "ashby":
            r = await request(
                http, "GET", f"https://api.ashbyhq.com/posting-api/job-board/{slug}", retries=1
            )
            return len(r.json().get("jobs", [])) if r.status_code == 200 else None
        if ats == "smartrecruiters":
            r = await request(
                http,
                "GET",
                f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
                retries=1,
            )
            total = int(r.json().get("totalFound") or 0) if r.status_code == 200 else 0
            return total or None  # unknown companies return 200 with 0 results
        if ats == "recruitee":
            r = await request(http, "GET", f"https://{slug}.recruitee.com/api/offers/", retries=1)
            return len(r.json().get("offers", [])) if r.status_code == 200 else None
        if ats == "workable":
            r = await request(
                http, "GET", f"https://apply.workable.com/api/v1/widget/accounts/{slug}", retries=1
            )
            return len(r.json().get("jobs", [])) if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    return None


async def probe_workday(http: httpx.AsyncClient, board: WorkdayBoard) -> int | None:
    url = f"https://{board.host}/wday/cxs/{board.tenant}/{board.site}/jobs"
    try:
        r = await request(
            http,
            "POST",
            url,
            json={"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""},
            headers={"Accept": "application/json", "Content-Type": "application/json"},
            retries=1,
        )
    except httpx.HTTPError:
        return None
    if r.status_code != 200:
        return None
    try:
        return int(r.json().get("total") or 0)
    except ValueError:
        return None


async def scan_careers_page(
    http: httpx.AsyncClient, url: str
) -> list[tuple[str, str | WorkdayBoard]]:
    try:
        r = await request(http, "GET", url, retries=1)
    except httpx.HTTPError:
        return []
    page = r.text
    found: list[tuple[str, str | WorkdayBoard]] = []
    for m in WORKDAY_RE.finditer(page):
        board = WorkdayBoard(
            host=f"{m.group(1)}.{m.group(2)}.myworkdayjobs.com", tenant=m.group(1), site=m.group(3)
        )
        found.append(("workday", board))
    for ats, pattern in LINK_PATTERNS:
        for m in pattern.finditer(page):
            slug = m.group(1).strip(".")
            if slug.lower() not in _IGNORE_SLUGS:
                found.append((ats, slug))
    # keep order, drop duplicates
    unique: list[tuple[str, str | WorkdayBoard]] = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


async def discover_company(http: httpx.AsyncClient, company: Company) -> Discovery:
    # Already configured: just verify it.
    if company.ats == "workday" and company.workday:
        n = await probe_workday(http, company.workday)
        return Discovery(
            company,
            n is not None,
            n or 0,
            "verified" if n is not None else "workday board not reachable",
        )
    if company.ats and company.slug:
        n = await probe(http, company.ats, company.slug)
        return Discovery(
            company,
            n is not None,
            n or 0,
            "verified" if n is not None else f"{company.ats}/{company.slug} not reachable",
        )

    # 1) careers page links
    if company.careers_url:
        for ats, ref in await scan_careers_page(http, company.careers_url):
            if ats == "workday" and isinstance(ref, WorkdayBoard):
                n = await probe_workday(http, ref)
                if n is not None:
                    company.ats, company.workday = "workday", ref
                    return Discovery(company, True, n, "found on careers page")
            elif isinstance(ref, str):
                n = await probe(http, ats, ref)
                if n is not None:
                    company.ats, company.slug = ats, ref
                    return Discovery(company, True, n, "found on careers page")

    # 2) slug guesses on each ATS
    for slug in slug_candidates(company):
        results = await asyncio.gather(*(probe(http, ats, slug) for ats in PROBE_ORDER))
        hits = [(n, ats) for ats, n in zip(PROBE_ORDER, results, strict=True) if n]
        if hits:
            n, ats = max(hits)
            company.ats, company.slug = ats, slug
            return Discovery(company, True, n, f"matched slug '{slug}'")
    return Discovery(
        company, False, 0, "no supported ATS found (covered by LinkedIn/Indeed/Google instead)"
    )


async def discover_all(
    http: httpx.AsyncClient, companies: list[Company], only_missing: bool = True
) -> list[Discovery]:
    sem = asyncio.Semaphore(6)

    async def one(c: Company) -> Discovery:
        if only_missing and c.ats:
            return Discovery(c, True, 0, "already set")
        async with sem:
            try:
                return await discover_company(http, c)
            except Exception as exc:
                return Discovery(c, False, 0, short_error(exc))

    return await asyncio.gather(*(one(c) for c in companies))
