"""Company career pages through their ATS job-board APIs."""

from __future__ import annotations

import asyncio

from ...http import short_error
from ...models import Job
from ..base import Source, SourceContext
from .boards import DETAILERS, FETCHERS, BotCheck


class ATSSource(Source):
    name = "ats"
    detail_sources = frozenset({"smartrecruiters", "workday"})

    def check(self, ctx: SourceContext) -> str | None:
        reason = super().check(ctx)
        if reason:
            return reason
        if not any(c.ats in FETCHERS for c in ctx.companies):
            return "no companies with a known ATS (run `job-radar discover-ats`)"
        return None

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        companies = [c for c in ctx.companies if c.ats in FETCHERS]
        sem = asyncio.Semaphore(8)
        workday = asyncio.Semaphore(1)  # one at a time: Workday watches for bursts
        blocked: list[str] = []  # Workday boards not read because of its bot check

        async def one(company) -> list[Job]:
            async with workday if company.ats == "workday" else sem:
                if self.out_of_time(margin=5):
                    return []
                if company.ats == "workday" and blocked:
                    blocked.append(company.name)
                    return []
                try:
                    return await FETCHERS[company.ats](ctx.http, company)
                except BotCheck:
                    blocked.append(company.name)
                    return []
                except Exception as exc:
                    self.warn(f"{company.name}: {short_error(exc)}")
                    return []

        results = await asyncio.gather(*(one(c) for c in companies))
        if blocked:
            self.warn(f"Workday blocks automated visits, skipped: {', '.join(blocked)}")
        return [job for jobs in results for job in jobs]

    async def fetch_details(self, ctx: SourceContext, jobs: list[Job]) -> None:
        sem = asyncio.Semaphore(6)

        async def one(job: Job) -> None:
            detailer = DETAILERS.get(job.source)
            if not detailer or not job.extra.get("needs_detail"):
                return
            async with sem:
                try:
                    await detailer(ctx.http, job)
                except Exception as exc:
                    self.warn(f"detail {job.company}: {short_error(exc)}")

        await asyncio.gather(*(one(j) for j in jobs))
