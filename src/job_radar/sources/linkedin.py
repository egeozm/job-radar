"""LinkedIn public (guest) job search, using LinkedIn's own experience-level filter.

List pages come from the guest search endpoint; full descriptions are fetched only for jobs that
pass the free prefilter, to keep request volume low.
"""

from __future__ import annotations

import asyncio
import html
import random
import re
from datetime import datetime
from itertools import product, zip_longest
from urllib.parse import parse_qs, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from ..apply_links import link_for
from ..config import LinkedInSearch
from ..http import request, short_error
from ..models import ApplyLink, Country, Job, LinkKind
from ..textutil import html_to_text, parse_iso
from .ats.common import level_hint
from .base import Source, SourceContext, or_query, search_terms

SEARCH_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{id}"
_ID_RE = re.compile(r"(?:jobPosting:|/view/(?:[^/?]*-)?)(\d{6,})")
_APPLY_RE = re.compile(r'<code id="applyUrl"[^>]*>\s*<!--"(.*?)"-->', re.S)


def _text(node) -> str:
    return " ".join(node.text().split()) if node is not None else ""


def parse_search_html(page: str, search_country: Country) -> list[Job]:
    tree = HTMLParser(page)
    jobs: list[Job] = []
    seen: set[str] = set()
    for card in tree.css("[data-entity-urn*='jobPosting']"):
        m = _ID_RE.search(card.attributes.get("data-entity-urn") or "")
        if not m or m.group(1) in seen:
            continue
        job_id = m.group(1)
        seen.add(job_id)
        title = _text(card.css_first(".base-search-card__title"))
        if not title:
            continue
        time_node = card.css_first("time")
        url = f"https://www.linkedin.com/jobs/view/{job_id}/"
        jobs.append(
            Job(
                source="linkedin",
                source_id=job_id,
                title=title,
                company=_text(card.css_first(".base-search-card__subtitle")),
                location=_text(card.css_first(".job-search-card__location")),
                url=url,
                posted_at=parse_iso(time_node.attributes.get("datetime")) if time_node else None,
                apply_links=[ApplyLink(url=url, kind=LinkKind.LINKEDIN, label="LinkedIn")],
                extra={"search_country": search_country.value, "needs_detail": True},
            )
        )
    return jobs


def parse_detail_html(page: str) -> dict:
    tree = HTMLParser(page)
    node = tree.css_first(".show-more-less-html__markup") or tree.css_first(".description__text")
    criteria: dict[str, str] = {}
    for item in tree.css(".description__job-criteria-item"):
        key = _text(item.css_first(".description__job-criteria-subheader"))
        if key:
            criteria[key] = _text(item.css_first(".description__job-criteria-text"))
    apply_url = None
    m = _APPLY_RE.search(page)
    if m:
        raw = html.unescape(m.group(1))
        apply_url = parse_qs(urlparse(raw).query).get("url", [raw])[0]
    return {
        "description": html_to_text(node.html) if node is not None else "",
        "criteria": criteria,
        "apply_url": apply_url,
    }


class LinkedInSource(Source):
    name = "linkedin"
    detail_sources = frozenset({"linkedin"})

    @staticmethod
    def _window_seconds(ctx: SourceContext, key: str) -> int:
        """How far back to search: since this same search last finished, so a search that was
        skipped because of rate limits catches up later (at most 7 days)."""
        hours = ctx.lookback_hours
        if ctx.db:
            last = ctx.db.meta_get(key)
            since_last = (
                (ctx.now - datetime.fromisoformat(last)).total_seconds() / 3600
                + ctx.settings.lookback_margin_hours
                if last
                else ctx.settings.first_run_lookback_hours
            )
            hours = max(hours, since_last)
        return int(min(max(hours, 1), 7 * 24) * 3600)

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        cfg = ctx.settings.source(self.name)
        pages = int(cfg.opt("pages_per_query", 2))
        lo, hi = cfg.opt("delay_seconds", [2.0, 5.0])
        found: dict[str, Job] = {}
        throttled = 0
        # Take turns between countries: if LinkedIn starts rate-limiting halfway through, every
        # country has had some searches.
        per_country = [
            [
                (country, rules, search, role)
                for search, role in product(
                    rules.linkedin_searches or [LinkedInSearch(location=rules.linkedin_location)],
                    ctx.settings.roles,
                )
            ]
            for country, rules in ctx.settings.countries.items()
        ]
        searches = [s for turn in zip_longest(*per_country) for s in turn if s]
        # Start where the last run stopped, so rate limits don't always hit the same countries.
        start = int(ctx.db.meta_get("linkedin_next", "0") or 0) % len(searches) if ctx.db else 0
        order = [*range(start, len(searches)), *range(start)]
        for index in order:
            country, rules, search, role = searches[index]
            if ctx.db:
                ctx.db.meta_set("linkedin_next", str(index))
            key = f"linkedin_at:{country.value}:{role.name}:{search.location}"
            keywords = or_query(search_terms(role, country))
            if search.require:
                keywords = f"({search.require}) AND ({keywords})"
            levels = search.experience_levels or rules.linkedin_experience_levels
            params = {
                "keywords": keywords,
                "location": search.location,
                "f_E": ",".join(str(x) for x in levels),
                "f_TPR": f"r{self._window_seconds(ctx, key)}",
                "sortBy": "DD",
                "start": 0,
            }
            if search.remote_only:
                params["f_WT"] = 2
            for _ in range(pages):
                if self.out_of_time(margin=30):
                    self.warn("stopped early to stay within the time budget")
                    return list(found.values())
                try:
                    resp = await request(
                        ctx.http, "GET", SEARCH_URL, params=params, retries=1, backoff=5
                    )
                except Exception as exc:
                    self.warn(f"{country}/{role.name}: {short_error(exc)}")
                    break
                if resp.status_code == 429:
                    throttled += 1
                    self.warn(f"rate-limited (429) on {country}/{role.name}")
                    if throttled >= 2:
                        return list(found.values())
                    await asyncio.sleep(20)
                    break
                if resp.status_code != 200:
                    self.warn(f"{country}/{role.name}: HTTP {resp.status_code}")
                    break
                cards = parse_search_html(resp.text, country)
                for job in cards:
                    job.remote = job.remote or search.remote_only
                    found.setdefault(job.source_id, job).remote |= job.remote
                params["start"] += len(cards)
                await asyncio.sleep(random.uniform(lo, hi))
                if len(cards) < 10:
                    if ctx.db:
                        ctx.db.meta_set(key, ctx.now.isoformat())
                    break
            else:
                if ctx.db:
                    ctx.db.meta_set(key, ctx.now.isoformat())
        return list(found.values())

    async def fetch_details(self, ctx: SourceContext, jobs: list[Job]) -> None:
        limit = int(ctx.settings.source(self.name).opt("max_detail_fetches", 40))
        todo = [j for j in jobs if j.extra.get("needs_detail")][:limit]
        for job in todo:
            try:
                resp = await request(
                    ctx.http, "GET", DETAIL_URL.format(id=job.source_id), retries=1, backoff=5
                )
            except Exception as exc:
                self.warn(f"detail {job.source_id}: {short_error(exc)}")
                continue
            if resp.status_code == 429:
                self.warn("detail pages rate-limited; remaining jobs scored on title only")
                break
            if resp.status_code != 200:
                continue
            detail = parse_detail_html(resp.text)
            job.description = detail["description"] or job.description
            job.extra["criteria"] = detail["criteria"]
            hint = level_hint(detail["criteria"].get("Seniority level"))
            if hint:
                job.extra["level_hint"] = hint
            if detail["apply_url"]:
                job.apply_links.insert(0, link_for(detail["apply_url"]))
            job.extra["needs_detail"] = False
            await asyncio.sleep(random.uniform(1.0, 2.5))
