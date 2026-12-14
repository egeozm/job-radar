"""Official job-search APIs: Adzuna (NL, ES, IT, BE), Jooble (one key per country), Google Jobs via SerpAPI, Kariyer.net via Apify."""

from __future__ import annotations

import asyncio
import hashlib
from datetime import timedelta

from ..apply_links import link_for
from ..http import request, short_error
from ..models import ApplyLink, Country, Job, LinkKind
from ..textutil import html_to_text, parse_iso, parse_relative
from .base import Source, SourceContext, search_terms

# --- Adzuna -------------------------------------------------------------------

ADZUNA_URL = "https://api.adzuna.com/v1/api/jobs/{cc}/search/1"


class AdzunaSource(Source):
    name = "adzuna"
    needs_key = "adzuna_app_id"

    def check(self, ctx: SourceContext) -> str | None:
        reason = super().check(ctx)
        if not reason and not ctx.secrets.adzuna_app_key:
            reason = "no ADZUNA_APP_KEY set"
        return reason

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        cfg = ctx.settings.source(self.name)
        per_page = int(cfg.opt("results_per_query", 50))
        exclude = cfg.opt("what_exclude", "senior lead principal manager director")
        found: dict[str, Job] = {}
        for country, rules in ctx.settings.countries.items():
            if not rules.adzuna_country:
                continue
            terms = cfg.opt("terms") or list(
                dict.fromkeys(t for role in ctx.settings.roles for t in role.search_terms_en)
            )
            for term in terms:
                params = {
                    "app_id": ctx.secrets.adzuna_app_id,
                    "app_key": ctx.secrets.adzuna_app_key,
                    "results_per_page": per_page,
                    "what_phrase": term,
                    "what_exclude": exclude,
                    "max_days_old": ctx.lookback_days,
                    "sort_by": "date",
                    "content-type": "application/json",
                }
                resp = await request(
                    ctx.http, "GET", ADZUNA_URL.format(cc=rules.adzuna_country), params=params
                )
                await asyncio.sleep(float(cfg.opt("delay_seconds", 0)))
                if resp.status_code in (401, 403):
                    self.warn(f"credentials rejected (HTTP {resp.status_code})")
                    return list(found.values())
                if resp.status_code != 200:
                    self.warn(f"'{term}': HTTP {resp.status_code}")
                    continue
                for r in resp.json().get("results", []):
                    url = r.get("redirect_url") or ""
                    lo, hi = r.get("salary_min"), r.get("salary_max")
                    salary = f"€{lo:,.0f}–{hi:,.0f}" if lo and hi and lo != hi else None
                    found.setdefault(
                        str(r["id"]),
                        Job(
                            source="adzuna",
                            source_id=str(r["id"]),
                            title=html_to_text(r.get("title")),
                            company=(r.get("company") or {}).get("display_name", ""),
                            location=(r.get("location") or {}).get("display_name", ""),
                            country=country,
                            url=url,
                            description=html_to_text(r.get("description")),
                            posted_at=parse_iso(r.get("created")),
                            salary=salary,
                            apply_links=[
                                ApplyLink(url=url, kind=LinkKind.AGGREGATOR, label="Adzuna")
                            ],
                            extra={"snippet": True},
                        ),
                    )
        return list(found.values())


# --- Jooble -------------------------------------------------------------------


class JoobleSource(Source):
    name = "jooble"

    def check(self, ctx: SourceContext) -> str | None:
        reason = super().check(ctx)
        if not reason and not any(ctx.secrets.jooble_key(c) for c in ctx.settings.countries):
            reason = "no JOOBLE_KEY_<country> set"
        return reason

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        cfg = ctx.settings.source(self.name)
        per_page = int(cfg.opt("results_per_query", 50))
        hosts = cfg.opt("hosts", {}) or {}
        custom = cfg.opt("queries", {}) or {}  # per-country search list replacing the role terms
        cutoff = ctx.since - timedelta(hours=ctx.settings.lookback_margin_hours)
        found: dict[str, Job] = {}
        for country, rules in ctx.settings.countries.items():
            key = ctx.secrets.jooble_key(country)
            if not key:
                continue
            host = hosts.get(country.value, "jooble.org")
            terms = custom.get(country.value) or list(
                dict.fromkeys(t for role in ctx.settings.roles for t in search_terms(role, country))
            )
            for term in terms:
                body = {
                    "keywords": term,
                    "location": rules.jooble_location,
                    "page": 1,
                    "ResultOnPage": per_page,
                }
                try:
                    resp = await request(ctx.http, "POST", f"https://{host}/api/{key}", json=body)
                except Exception as exc:
                    self.warn(f"{country} '{term}': {short_error(exc)}")
                    continue
                if resp.status_code == 403:
                    self.warn(f"{country} key rejected (HTTP 403)")
                    break
                if resp.status_code == 429:
                    self.warn(f"{country} daily request limit reached")
                    break
                if resp.status_code != 200:
                    self.warn(f"{country} '{term}': HTTP {resp.status_code}")
                    continue
                for j in resp.json().get("jobs", []):
                    posted = parse_iso(j.get("updated"))
                    if posted and posted < cutoff:
                        continue
                    url = j.get("link") or ""
                    found.setdefault(
                        str(j.get("id") or url),
                        Job(
                            source="jooble",
                            source_id=str(j.get("id") or url),
                            title=html_to_text(j.get("title")),
                            company=j.get("company") or "",
                            location=j.get("location") or "",
                            country=country,
                            url=url,
                            description=html_to_text(j.get("snippet")),
                            posted_at=posted,
                            salary=j.get("salary") or None,
                            apply_links=[
                                ApplyLink(url=url, kind=LinkKind.AGGREGATOR, label="Jooble")
                            ],
                            extra={"snippet": True, "via": j.get("source")},
                        ),
                    )
        return list(found.values())


# --- Google Jobs via SerpAPI ---------------------------------------------------

SERPAPI_SEARCH = "https://serpapi.com/search.json"
SERPAPI_ACCOUNT = "https://serpapi.com/account.json"


class GoogleJobsSource(Source):
    name = "google_jobs"
    needs_key = "serpapi_key"

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        cfg = ctx.settings.source(self.name)
        key = ctx.secrets.serpapi_key
        acct = await request(ctx.http, "GET", SERPAPI_ACCOUNT, params={"api_key": key})
        if acct.status_code != 200:
            self.warn(f"account check failed (HTTP {acct.status_code})")
            return []
        info = acct.json()
        left = int(info.get("total_searches_left", info.get("plan_searches_left", 0)) or 0)
        budget = min(int(cfg.opt("max_searches_per_run", 3)), left - int(cfg.opt("reserve", 10)))
        if budget <= 0:
            self.warn(f"monthly search quota nearly used ({left} left); skipped")
            return []

        combos = [
            (c, r, role) for c, r in ctx.settings.countries.items() for role in ctx.settings.roles
        ]
        start = int(ctx.db.meta_get("google_jobs_rr", "0") or 0) if ctx.db else 0
        chosen = [combos[(start + i) % len(combos)] for i in range(min(budget, len(combos)))]
        if ctx.db:
            ctx.db.meta_set("google_jobs_rr", str((start + len(chosen)) % len(combos)))

        found: dict[str, Job] = {}
        for country, rules, role in chosen:
            params = {
                "engine": "google_jobs",
                "q": f"{role.google_query} {rules.google_level_query}",
                "location": rules.google_location,
                "gl": rules.google_gl,
                "hl": "en",
                "api_key": key,
            }
            resp = await request(ctx.http, "GET", SERPAPI_SEARCH, params=params)
            data = resp.json() if resp.status_code == 200 else {}
            if resp.status_code != 200 or data.get("error"):
                self.warn(
                    f"{country}/{role.name}: {data.get('error') or f'HTTP {resp.status_code}'}"
                )
                continue
            for j in data.get("jobs_results", []):
                links = [
                    link_for(o["link"], o.get("title", ""))
                    for o in j.get("apply_options") or []
                    if o.get("link")
                ]
                links.sort(key=lambda link: link.kind != LinkKind.ATS_FORM)
                ident = hashlib.sha1((j.get("job_id") or j.get("title", "")).encode()).hexdigest()[
                    :20
                ]
                ext = j.get("detected_extensions") or {}
                found.setdefault(
                    ident,
                    Job(
                        source="google_jobs",
                        source_id=ident,
                        title=j.get("title", ""),
                        company=j.get("company_name", ""),
                        location=j.get("location", ""),
                        remote=bool(ext.get("work_from_home")),
                        url=(links[0].url if links else j.get("share_link", "")),
                        description=j.get("description", ""),
                        posted_at=parse_relative(ext.get("posted_at"), ctx.now),
                        apply_links=links,
                        extra={"search_country": country.value, "via": j.get("via")},
                    ),
                )
        return list(found.values())


# --- Kariyer.net via an Apify actor ------------------------------------------------

APIFY_RUN = "https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"


class KariyerApifySource(Source):
    name = "kariyer_apify"
    needs_key = "apify_token"

    async def fetch(self, ctx: SourceContext) -> list[Job]:
        if Country.TR not in ctx.settings.countries:
            return []
        cfg = ctx.settings.source(self.name)
        actor = cfg.opt("actor", "unfenced-group~kariyer-net-scraper")
        found: dict[str, Job] = {}
        for query in cfg.opt("queries", []):
            if self.out_of_time(margin=60):
                break
            body = {
                "searchQuery": query,
                "maxResults": int(cfg.opt("max_results_per_query", 25)),
                "daysOld": ctx.lookback_days,
                "fetchDetails": True,
                "skipReposts": True,
            }
            try:
                resp = await request(
                    ctx.http,
                    "POST",
                    APIFY_RUN.format(actor=actor),
                    params={"timeout": 180},
                    json=body,
                    headers={"Authorization": f"Bearer {ctx.secrets.apify_token}"},
                    timeout=210,
                    retries=0,
                )
            except Exception as exc:
                self.warn(f"'{query}': {short_error(exc)}")
                continue
            if resp.status_code == 400 and "run-failed" in resp.text:
                continue  # the actor marks a search with no new jobs as a failed run
            if resp.status_code not in (200, 201):
                self.warn(f"'{query}': HTTP {resp.status_code}")
                continue
            for it in resp.json() or []:
                url = it.get("url") or ""
                if not url:
                    continue
                ident = str(it.get("id") or hashlib.sha1(url.encode()).hexdigest()[:20])
                location = ", ".join(x for x in (it.get("district"), it.get("location")) if x)
                found.setdefault(
                    ident,
                    Job(
                        source="kariyer",
                        source_id=ident,
                        title=it.get("title", ""),
                        company=it.get("company", ""),
                        location=location,
                        country=Country.TR,
                        url=url,
                        description=it.get("descriptionText")
                        or html_to_text(it.get("descriptionHtml")),
                        posted_at=parse_iso(it.get("publishDate")),
                        apply_links=[
                            ApplyLink(url=url, kind=LinkKind.AGGREGATOR, label="Kariyer.net")
                        ],
                    ),
                )
        return list(found.values())
