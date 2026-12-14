"""Platsbanken: Sweden's public job board, through the official open JobSearch API (no key needed).

API docs: https://jobsearch.api.jobtechdev.se
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..apply_links import link_for
from ..http import request
from ..models import ApplyLink, Country, Job, LinkKind
from .base import Source, SourceContext

SEARCH_URL = "https://jobsearch.api.jobtechdev.se/search"
PAGE = 100  # the API's maximum
MAX_OFFSET = 2000  # the API's maximum
SWEDEN = ZoneInfo("Europe/Stockholm")


def parse_ad(ad: dict[str, Any]) -> Job | None:
    url = ad.get("webpage_url") or ""
    title = (ad.get("headline") or "").strip()
    if not url or not title or ad.get("removed"):
        return None
    address = ad.get("workplace_address") or {}
    country = address.get("country")
    places = (address.get("municipality") or address.get("city"), address.get("region"), country)
    links = [ApplyLink(url=url, kind=LinkKind.AGGREGATOR, label="Platsbanken")]
    form = (ad.get("application_details") or {}).get("url")
    if form and form.startswith("http"):
        links.insert(0, link_for(form))
    posted = ad.get("publication_date")
    employer = ad.get("employer") or {}
    criteria = {}
    if ad.get("experience_required") is not None:
        criteria["Work experience required"] = "yes" if ad["experience_required"] else "no"
    languages = [x.get("label") for x in (ad.get("must_have") or {}).get("languages") or []]
    if any(languages):
        criteria["Required languages"] = ", ".join(x for x in languages if x)
    return Job(
        source="platsbanken",
        source_id=str(ad["id"]),
        title=title,
        company=employer.get("name") or employer.get("workplace") or "",
        location=", ".join(x for x in places if x),
        country=Country.SE if country in (None, "Sverige") else None,
        url=url,
        description=((ad.get("description") or {}).get("text") or "").strip(),
        posted_at=datetime.fromisoformat(posted).replace(tzinfo=SWEDEN) if posted else None,
        apply_links=links,
        extra={"criteria": criteria} if criteria else {},
    )


class PlatsbankenSource(Source):
    name = "platsbanken"

    def check(self, ctx: SourceContext) -> str | None:
        if Country.SE not in ctx.settings.countries:
            return "Sweden is not in settings"
        return super().check(ctx)

    def _minutes_back(self, ctx: SourceContext) -> int:
        """Since this source last worked; the first time, as far back as jobs are accepted."""
        hours = float(ctx.lookback_hours)
        if ctx.db:
            last = ctx.db.meta_get(f"last_fetch:{self.name}")
            since_last = (
                (ctx.now - datetime.fromisoformat(last)).total_seconds() / 3600
                + ctx.settings.lookback_margin_hours
                if last
                else ctx.settings.thresholds.max_age_days * 24
            )
            hours = max(hours, since_last)
        return int(min(hours, ctx.settings.thresholds.max_age_days * 24) * 60)

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        cfg = ctx.settings.source(self.name)
        searches: list[dict[str, str]] = [
            {"occupation-field": field} for field in cfg.opt("occupation_fields", [])
        ]
        searches += [{"q": term} for term in cfg.opt("queries", [])]
        minutes = self._minutes_back(ctx)
        found: dict[str, Job] = {}
        for search in searches:
            offset = 0
            while offset <= MAX_OFFSET and not self.out_of_time():
                resp = await request(
                    ctx.http,
                    "GET",
                    SEARCH_URL,
                    params={
                        **search,
                        "published-after": minutes,
                        "sort": "pubdate-desc",
                        "limit": PAGE,
                        "offset": offset,
                    },
                )
                if resp.status_code != 200:
                    self.warn(f"{next(iter(search.values()))}: HTTP {resp.status_code}")
                    break
                ads = resp.json().get("hits") or []
                for ad in ads:
                    job = parse_ad(ad)
                    if job:
                        found.setdefault(job.source_id, job)
                if len(ads) < PAGE:
                    break
                offset += PAGE
        if not found and self.warnings:
            raise RuntimeError(self.warnings[0])  # not counted as a successful fetch
        return list(found.values())
