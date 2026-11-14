"""Source interface: every job board / ATS adapter returns normalized `Job`s."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from datetime import datetime
from math import ceil
from typing import TYPE_CHECKING

import httpx

from ..config import Company, CountryRules, RoleFamily, Secrets, Settings
from ..http import short_error
from ..models import Country, Job

if TYPE_CHECKING:
    from ..db import DB


@dataclass
class SourceContext:
    settings: Settings
    secrets: Secrets
    http: httpx.AsyncClient
    since: datetime  # only jobs posted after this matter (boards that support it)
    now: datetime
    companies: list[Company] = field(default_factory=list)
    db: DB | None = None

    @property
    def lookback_hours(self) -> int:
        return max(1, ceil((self.now - self.since).total_seconds() / 3600))

    @property
    def lookback_days(self) -> int:
        return max(1, ceil(self.lookback_hours / 24))


class Source:
    """Base class. Subclasses set `name` and implement `fetch` (and `fetch_details` if needed)."""

    name: str = "source"
    needs_key: str | None = None  # Secrets attribute that must be set
    detail_sources: frozenset[str] = (
        frozenset()
    )  # Job.source values whose details this source fills

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.deadline: float = float("inf")

    def check(self, ctx: SourceContext) -> str | None:
        """Return a reason to skip this source, or None if it can run."""
        if not ctx.settings.source(self.name).enabled:
            return "disabled in settings"
        if self.needs_key and not getattr(ctx.secrets, self.needs_key):
            return f"no {self.needs_key.upper()} set"
        return None

    def out_of_time(self, margin: float = 0.0) -> bool:
        return time.monotonic() + margin >= self.deadline

    def warn(self, msg: str) -> None:
        if len(self.warnings) < 20:
            self.warnings.append(msg)

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        raise NotImplementedError

    async def fetch_details(self, ctx: SourceContext, jobs: list[Job]) -> None:
        """Fill in descriptions for jobs that passed the prefilter. Default: nothing to do."""
        return None


@dataclass
class SourceResult:
    name: str
    jobs: list[Job]
    error: str | None = None
    skipped: str | None = None
    warnings: list[str] = field(default_factory=list)
    seconds: float = 0.0


def _too_soon(source: Source, ctx: SourceContext) -> str | None:
    """Paid/quota-limited sources can be set to run less often than the schedule."""
    every = float(ctx.settings.source(source.name).opt("min_hours_between_runs", 0) or 0)
    last = ctx.db.meta_get(f"last_fetch:{source.name}") if ctx.db and every else None
    if not last:
        return None
    hours = (ctx.now - datetime.fromisoformat(last)).total_seconds() / 3600
    if hours < every:
        return f"ran {hours:.0f}h ago; runs every {every:.0f}h to save quota"
    return None


async def run_source(source: Source, ctx: SourceContext, timeout: float) -> SourceResult:
    reason = source.check(ctx) or _too_soon(source, ctx)
    if reason:
        return SourceResult(source.name, [], skipped=reason)
    start = time.monotonic()
    source.deadline = start + timeout - 15
    try:
        jobs = await asyncio.wait_for(source.fetch(ctx), timeout)
        error = None
    except TimeoutError:
        jobs, error = [], f"timed out after {timeout:.0f}s"
    except Exception as exc:  # one source must never break the run
        jobs, error = [], short_error(exc)
    if error is None and ctx.db:
        ctx.db.meta_set(f"last_fetch:{source.name}", ctx.now.isoformat())
    return SourceResult(
        source.name,
        jobs,
        error=error,
        warnings=list(source.warnings),
        seconds=time.monotonic() - start,
    )


# ---------------------------------------------------------------------------
# Query helpers shared by the board adapters


def search_terms(role: RoleFamily, country: Country) -> list[str]:
    terms = list(role.search_terms_en)
    if country == Country.TR:
        terms += role.search_terms_tr
    return terms


def or_query(terms: list[str]) -> str:
    return " OR ".join(f'"{t}"' if " " in t else t for t in terms)


def country_items(settings: Settings) -> list[tuple[Country, CountryRules]]:
    return list(settings.countries.items())
