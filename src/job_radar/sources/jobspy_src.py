"""Indeed and Glassdoor through JobSpy (MIT)."""

from __future__ import annotations

import asyncio
import math
import random
from datetime import UTC, date, datetime
from typing import Any

from ..apply_links import link_for
from ..http import short_error
from ..models import ApplyLink, Country, Job, LinkKind
from .ats.common import level_hint
from .base import Source, SourceContext, or_query, search_terms


def _clean(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if isinstance(value, (list, dict)):
        return value
    try:
        import pandas as pd

        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _to_datetime(value: Any) -> datetime | None:
    value = _clean(value)
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if hasattr(value, "to_pydatetime"):
        dt = value.to_pydatetime()
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def _salary(row: dict[str, Any]) -> str | None:
    lo, hi = _clean(row.get("min_amount")), _clean(row.get("max_amount"))
    if lo is None and hi is None:
        return None
    cur = _clean(row.get("currency")) or ""
    interval = _clean(row.get("interval")) or ""
    rng = f"{lo:,.0f}–{hi:,.0f}" if lo is not None and hi is not None else f"{(lo or hi):,.0f}"
    return f"{cur} {rng} {interval}".strip()


def frame_to_jobs(frame: Any, site: str, country: Country) -> list[Job]:
    if frame is None or len(frame) == 0:
        return []
    label = site.capitalize()
    jobs = []
    for row in frame.to_dict(orient="records"):
        url = _clean(row.get("job_url"))
        title = _clean(row.get("title"))
        if not url or not title:
            continue
        links = []
        direct = _clean(row.get("job_url_direct"))
        if direct:
            links.append(link_for(direct))
        links.append(ApplyLink(url=url, kind=LinkKind.AGGREGATOR, label=label))
        jobs.append(
            Job(
                source=site,
                source_id=str(_clean(row.get("id")) or url),
                title=str(title).strip(),
                company=str(_clean(row.get("company")) or ""),
                location=str(_clean(row.get("location")) or ""),
                remote=bool(_clean(row.get("is_remote"))),
                url=url,
                description=str(_clean(row.get("description")) or ""),
                posted_at=_to_datetime(row.get("date_posted")),
                salary=_salary(row),
                apply_links=links,
                extra={
                    "search_country": country.value,
                    "level_hint": level_hint(_clean(row.get("job_level"))),
                },
            )
        )
    return jobs


class JobSpySource(Source):
    def __init__(self, site: str) -> None:
        super().__init__()
        self.site = site
        self.name = site

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        from jobspy import scrape_jobs  # heavy import, only when the source runs

        cfg = ctx.settings.source(self.name)
        wanted = int(cfg.opt("results_per_query", 40))
        found: dict[str, Job] = {}
        for country, rules in ctx.settings.countries.items():
            if self.site == "glassdoor" and country == Country.TR:
                continue  # Glassdoor has no Turkey site
            for role in ctx.settings.roles:
                if self.out_of_time(margin=60):
                    self.warn("stopped early to stay within the time budget")
                    return list(found.values())
                term = or_query(search_terms(role, country))
                if rules.indeed_level_terms:
                    term = f"({or_query(rules.level_terms)}) ({term})"
                try:
                    frame = await asyncio.to_thread(
                        scrape_jobs,
                        site_name=[self.site],
                        search_term=term,
                        location=rules.indeed_location or None,
                        country_indeed=rules.indeed_country,
                        hours_old=ctx.lookback_hours,
                        results_wanted=wanted,
                        description_format="markdown",
                        verbose=0,
                    )
                except Exception as exc:
                    self.warn(f"{country}/{role.name}: {short_error(exc)}")
                    continue
                for job in frame_to_jobs(frame, self.site, country):
                    found.setdefault(job.source_id, job)
                await asyncio.sleep(random.uniform(1.5, 3.5))
        return list(found.values())
