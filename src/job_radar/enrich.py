"""Enrichment: full posting text for snippet-only sources, and the IND recognised-sponsor register."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta

import httpx
import trafilatura
from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .db import DB
from .http import request
from .models import Job
from .textutil import norm_company

IND_URL = (
    "https://ind.nl/en/public-register-recognised-sponsors/"
    "public-register-regular-labour-and-highly-skilled-migrants"
)


async def fetch_full_text(http: httpx.AsyncClient, job: Job) -> bool:
    """Replace a short snippet with the full posting text extracted from the job page."""
    if len(job.description) >= 800 and not job.extra.get("snippet"):
        return False
    try:
        resp = await request(http, "GET", job.url, retries=1)
    except httpx.HTTPError:
        return False
    if resp.status_code != 200 or "html" not in resp.headers.get("content-type", "html"):
        return False
    text = await asyncio.to_thread(
        trafilatura.extract,
        resp.text,
        include_comments=False,
        include_tables=False,
        favor_recall=True,
    )
    if text and len(text) > len(job.description):
        job.description = text
        job.extra["snippet"] = False
        return True
    return False


async def fetch_full_texts(http: httpx.AsyncClient, jobs: list[Job], limit: int) -> int:
    todo = [j for j in jobs if j.extra.get("snippet") or len(j.description) < 300][:limit]
    sem = asyncio.Semaphore(5)

    async def one(job: Job) -> bool:
        async with sem:
            return await fetch_full_text(http, job)

    results = await asyncio.gather(*(one(j) for j in todo))
    return sum(results)


# ---------------------------------------------------------------------------
# IND public register (recognised sponsors for highly skilled migrants)


def parse_ind_register(page: str) -> list[tuple[str, str, str]]:
    tree = HTMLParser(page)
    rows: list[tuple[str, str, str]] = []
    for tr in tree.css("table tr"):
        cells = tr.css("th, td")  # the organisation name is the row header (<th>), KvK a <td>
        if len(cells) < 2:
            continue
        name = " ".join(cells[0].text().split())
        kvk = " ".join(cells[1].text().split())
        if name and kvk.replace(" ", "").isdigit():  # skips the header row
            rows.append((name, norm_company(name), kvk))
    return rows


async def sync_ind_register(
    http: httpx.AsyncClient, db: DB, now: datetime, max_age_days: int = 7
) -> str:
    last = db.meta_get("ind_synced_at")
    have = len(db.ind_norms())
    if last and have > 1000 and now - datetime.fromisoformat(last) < timedelta(days=max_age_days):
        return f"cached ({have} sponsors)"
    try:
        resp = await request(http, "GET", IND_URL, retries=2)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        return f"refresh failed ({type(exc).__name__}); using {have} cached"
    rows = parse_ind_register(resp.text)
    if len(rows) < 1000:  # page layout changed; keep the old copy
        return f"refresh parsed only {len(rows)} rows; using {have} cached"
    db.ind_replace(rows)
    db.meta_set("ind_synced_at", now.isoformat())
    return f"refreshed ({len(rows)} sponsors)"


class SponsorIndex:
    """Match a posting's company name against the IND register (exact or token-prefix match)."""

    def __init__(self, norms: list[str]):
        self.exact = {n for n in norms if n}
        self.by_first: dict[str, list[str]] = defaultdict(list)
        for n in self.exact:
            self.by_first[n.split()[0]].append(n)

    def __bool__(self) -> bool:
        return bool(self.exact)

    def is_sponsor(self, company: str) -> bool | None:
        if not self.exact:
            return None
        name = norm_company(company)
        if not name:
            return None
        if name in self.exact:
            return True
        first = name.split()[0]
        for cand in self.by_first.get(first, []):
            if cand.startswith(name + " ") or name.startswith(cand + " "):
                return True
        # "Elastic" vs "Elasticsearch B.V.": allow a word prefix for distinctive names only
        if len(name) >= 5 and " " not in name:
            for key, cands in self.by_first.items():
                if key.startswith(name) and len(key) <= len(name) + 8 and cands:
                    return True
        return False
