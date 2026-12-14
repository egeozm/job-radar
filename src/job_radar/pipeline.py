"""One run: collect → dedupe → filter → enrich → score → country gate → letters → notify → save state."""

from __future__ import annotations

import asyncio
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from rich.console import Console

from .apply_links import best_apply_link
from .config import Company, Profile, Secrets, Settings
from .db import DB, DIGEST, DUPLICATE, FILTERED, GATED, LOW, QUEUED, TOP, WAITING
from .enrich import SponsorIndex, fetch_full_texts, sync_ind_register
from .filters import Candidate, Rules, dedupe_batch, same_title
from .http import make_client, short_error
from .instant import Inbox, ingest_inbox
from .llm.client import AccountProblem, BudgetExceeded, Claude, LLMRefusal
from .llm.merger import Merger
from .llm.schemas import JobAssessment
from .llm.scorer import Scorer
from .llm.writer import LetterWriter
from .models import Country, Job, utcnow
from .notify.messages import (
    Match,
    by_country,
    card_html,
    card_keyboard,
    country_header_html,
    digest_html,
    digest_keyboard,
    summary_html,
)
from .notify.telegram import Telegram, ingest_feedback
from .render import render_letter_pdf
from .scoring import final_score, gate, permit_flag
from .sources import TIMEOUTS, SourceContext, SourceResult, build_sources, run_source

MAX_TEXT_TRIES = 4  # runs, so about a day


@dataclass
class RunStats:
    fetched: int = 0
    new: int = 0
    filtered: int = 0
    duplicates: int = 0
    passed: int = 0
    merged: int = 0  # repeats of a job that was sent, under another title
    waiting: int = 0  # full text not fetched yet, tried again next run
    scored: int = 0
    gated: int = 0
    top: int = 0
    digest: int = 0
    letters: int = 0
    feedback: int = 0
    cost: float = 0.0
    problems: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)  # need your action: shown first, with ❗
    drop_reasons: Counter = field(default_factory=Counter)
    sources: list[SourceResult] = field(default_factory=list)
    countries: list[Country] = field(default_factory=list)  # searched in this run
    country_top: Counter = field(default_factory=Counter)
    country_good: Counter = field(default_factory=Counter)
    inbox_files: list[Path] = field(default_factory=list)  # ingested taps, delete after saving

    def alert(self, msg: str) -> None:
        if msg not in self.alerts:
            self.alerts.append(msg)

    def drop(self, reason: str) -> None:
        self.filtered += 1
        self.drop_reasons[re.sub(r"'.*?'|\d+", "…", reason)] += 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "fetched": self.fetched,
            "new": self.new,
            "filtered": self.filtered,
            "duplicates": self.duplicates,
            "passed": self.passed,
            "waiting": self.waiting,
            "merged": self.merged,
            "scored": self.scored,
            "gated": self.gated,
            "top": self.top,
            "digest": self.digest,
            "letters": self.letters,
            "feedback": self.feedback,
            "cost": round(self.cost, 4),
            "problems": self.problems,
            "alerts": self.alerts,
            "by_country": {
                c.value: {"top": self.country_top[c], "good": self.country_good[c]}
                for c in self.countries
            },
            "drop_reasons": dict(self.drop_reasons.most_common(15)),
            "sources": {
                r.name: {
                    "jobs": len(r.jobs),
                    "error": r.error,
                    "skipped": r.skipped,
                    "warnings": r.warnings,
                    "seconds": round(r.seconds, 1),
                }
                for r in self.sources
            },
        }


# ---------------------------------------------------------------------------
# Notifiers


class TelegramNotifier:
    def __init__(self, tg: Telegram, db: DB, letters: bool = True):
        self.tg = tg
        self.db = db
        self.letters = letters  # False: no ✍️ buttons

    async def country(self, country: Country, tops: int, goods: int) -> None:
        await self.tg.send_message(country_header_html(country, tops, goods))

    async def top(self, m: Match, now: datetime) -> None:
        mid = await self.tg.send_message(
            card_html(m, now, self.letters), buttons=card_keyboard(m, self.letters)
        )
        self.db.record_notification(m.uid, "card", mid)
        if m.letter_text:
            await self.tg.send_message(m.letter_text, html=False, reply_to=mid)
        if m.pdf_path:
            await self.tg.send_document(
                m.pdf_path, caption=f"📎 Cover letter · {m.cand.job.company}", reply_to=mid
            )

    async def digest(self, items: list[Match], now: datetime) -> None:
        mid = await self.tg.send_message(
            digest_html(items, now, self.letters), buttons=digest_keyboard(items, self.letters)
        )
        for m in items:
            self.db.record_notification(m.uid, "digest", mid)

    async def summary(self, text: str) -> None:
        await self.tg.send_message(text)


def _plain(text: str) -> str:
    return html.unescape(re.sub(r"</?[a-z][^>]*>", "", text))


class ConsoleNotifier:
    """Dry runs: print what would be sent; PDFs are written to out/."""

    def __init__(self, console: Console, letters: bool = True):
        self.console = console
        self.letters = letters

    async def country(self, country: Country, tops: int, goods: int) -> None:
        self.console.rule("[bold]" + _plain(country_header_html(country, tops, goods)))

    async def top(self, m: Match, now: datetime) -> None:
        self.console.rule(f"[bold]TOP MATCH {m.score}/100")
        self.console.print(_plain(card_html(m, now, self.letters)), markup=False, highlight=False)
        link = best_apply_link(m.cand.job)
        self.console.print(f"⚡ Quick apply → {link.url}  [{link.kind.value}]", markup=False)
        if m.letter_text:
            self.console.print(
                "\n--- cover letter ---\n" + m.letter_text, markup=False, highlight=False
            )
        if m.pdf_path:
            self.console.print(f"📎 {m.pdf_path}", markup=False)

    async def digest(self, items: list[Match], now: datetime) -> None:
        self.console.rule("[bold]GOOD MATCHES")
        self.console.print(
            _plain(digest_html(items, now, self.letters)), markup=False, highlight=False
        )
        for i, m in enumerate(items, 1):
            self.console.print(f"⚡ Apply {i} → {best_apply_link(m.cand.job).url}", markup=False)

    async def summary(self, text: str) -> None:
        self.console.rule("[bold]SUMMARY")
        self.console.print(_plain(text), markup=False, highlight=False)


# ---------------------------------------------------------------------------
# Stages


async def _collect(
    ctx: SourceContext, only: set[str] | None, stats: RunStats
) -> tuple[list, list[Job]]:
    sources = [s for s in build_sources() if not only or s.name in only]
    results = await asyncio.gather(
        *(run_source(s, ctx, TIMEOUTS.get(s.name, 180)) for s in sources)
    )
    stats.sources = list(results)
    jobs = [job for r in results for job in r.jobs]
    stats.fetched = len(jobs)
    return sources, jobs


def _record(db: DB, cand: Candidate, status: str, reason: str | None = None) -> None:
    db.forget_waiting(cand.job.uid)  # a job that waited for its text gets its new status
    db.insert_job(
        cand.job,
        status=status,
        reason=reason,
        title_norm=cand.title_norm,
        company_norm=cand.company_norm,
    )


async def _filter_new(
    jobs: list[Job],
    sources: list,
    ctx: SourceContext,
    rules: Rules,
    db: DB,
    now: datetime,
    stats: RunStats,
) -> list[Candidate]:
    seen: set[str] = set()
    new: list[Job] = []
    for job in jobs:
        if job.uid in seen or db.has_job(job.uid):
            continue
        seen.add(job.uid)
        new.append(job)
    stats.new = len(new)
    waiting = db.waiting_jobs(ctx.settings.thresholds.max_age_days)

    cands: list[Candidate] = []
    for job in waiting + new:  # waiting first: they get their text first
        cand = Candidate.of(job)
        reason = rules.prefilter(cand, now)
        if reason:
            _record(db, cand, FILTERED, reason)
            stats.drop(reason)
        else:
            cands.append(cand)

    cands, dups = dedupe_batch(cands)
    fresh: list[Candidate] = []
    for cand in cands:
        # Same job already handled in an earlier run? Only rows that passed the filters count: a copy
        # that was filtered on another board (e.g. vague location) must not hide a good copy.
        country = cand.job.country.value if cand.job.country else None
        prior = [
            r
            for r in db.recent_company_titles(cand.company_norm, country)
            if r["status"] in (QUEUED, LOW, GATED, DIGEST, TOP)
            and same_title(r["title_norm"], cand.title_norm)
        ]
        if prior:
            _record(db, cand, DUPLICATE, f"same job as {prior[0]['uid']}")
            stats.duplicates += 1
        else:
            fresh.append(cand)
    for dup, kept in dups:
        _record(db, dup, DUPLICATE, f"same job as {kept.job.uid}")
        stats.duplicates += 1
    db.commit()

    # Details only for survivors (LinkedIn pages, SmartRecruiters/Workday postings), then full text for snippets.
    for source in sources:
        mine = [c.job for c in fresh if c.job.source in source.detail_sources]
        if mine:
            try:
                await asyncio.wait_for(source.fetch_details(ctx, mine), 420)
            except Exception as exc:  # keep going with whatever we have
                stats.problems.append(f"{source.name} details: {short_error(exc)}")
    await fetch_full_texts(
        ctx.http, [c.job for c in fresh], limit=ctx.settings.thresholds.max_detail_fetches
    )

    kept: list[Candidate] = []
    for cand in fresh:
        if cand.job.source == "linkedin" and not cand.job.description:
            # Without the text the language and experience rules can't be checked.
            tries = cand.job.extra["text_tries"] = cand.job.extra.get("text_tries", 0) + 1
            if tries < MAX_TEXT_TRIES:
                _record(db, cand, WAITING)
                stats.waiting += 1
                continue
            reason = "full text never became available"
        else:
            reason = rules.content_filter(cand)
        if reason:
            _record(db, cand, FILTERED, reason)
            stats.drop(reason)
        else:
            _record(db, cand, QUEUED)
            kept.append(cand)
    stats.passed = len(kept)
    db.commit()
    return kept


async def _score(
    pool: list[Candidate],
    scorer: Scorer,
    settings: Settings,
    profile: Profile,
    db: DB,
    now: datetime,
    stats: RunStats,
) -> list[Match]:
    matches: list[Match] = []

    errors: list[str] = []

    async def one(cand: Candidate) -> None:
        try:
            a = await scorer.assess(cand, now)
        except AccountProblem as exc:
            stats.alert(str(exc))
            return
        except BudgetExceeded:
            stats.alert(
                f"Monthly Claude budget (${settings.llm.monthly_budget_usd:.0f}) reached: scoring is "
                "paused until next month or until you raise monthly_budget_usd. Jobs stay queued."
            )
            return
        except LLMRefusal:
            db.update_job(cand.job.uid, status=FILTERED, reason="Claude declined to assess")
            return
        except Exception as exc:
            db.bump_attempts(cand.job.uid)
            errors.append(short_error(exc))
            stats.problems.append(f"scoring {cand.job.company}: {short_error(exc)}")
            return
        stats.scored += 1
        reason = gate(a, cand, settings)
        score, notes = final_score(a, cand, settings, profile, now)
        db.save_score(cand.job.uid, settings.llm.score_model, score, a.model_dump())
        if reason:
            stats.gated += 1
            db.update_job(cand.job.uid, status=GATED, reason=reason)
            return
        status = (
            TOP
            if score >= settings.thresholds.top
            else DIGEST
            if score >= settings.thresholds.digest
            else LOW
        )
        db.update_job(cand.job.uid, status=status if status == LOW else QUEUED, reason=None)
        if status != LOW:
            matches.append(Match(cand, a, score, notes, permit=permit_flag(a, cand, profile)))

    await asyncio.gather(*(one(c) for c in pool))
    db.commit()
    if errors and len(errors) >= max(3, len(pool) // 2):
        stats.alert(f"Claude scoring failed for {len(errors)} of {len(pool)} jobs ({errors[0]}).")
    return sorted(matches, key=lambda m: m.score, reverse=True)


async def _write_letters(
    targets: list[Match],
    writer: LetterWriter,
    profile: Profile,
    out_dir: Path,
    now: datetime,
    db: DB,
    stats: RunStats,
) -> None:
    async def one(m: Match) -> None:
        try:
            result = await writer.write(m.cand, m.assessment, now)
        except AccountProblem as exc:
            stats.alert(str(exc))
            return
        except BudgetExceeded:
            stats.alert(
                "Cover letters paused: 85% of the monthly Claude budget is used. Matches are still "
                "sent; tap ✍️ Letter later or raise monthly_budget_usd."
            )
            return
        except Exception as exc:
            stats.problems.append(f"letter {m.cand.job.company}: {short_error(exc)}")
            return
        m.letter_text, m.letter_tips, m.letter_flagged = (
            result.text,
            result.letter.cv_tips,
            result.flagged,
        )
        db.save_letter(
            m.uid,
            result.language,
            result.text,
            result.letter.cv_tips,
            result.flagged,
            writer.settings.llm.letter_model,
        )
        try:
            m.pdf_path = await asyncio.to_thread(
                render_letter_pdf, result.text, profile, m.cand.job, out_dir, result.language
            )
        except Exception as exc:
            stats.problems.append(f"PDF {m.cand.job.company}: {short_error(exc)}")
        stats.letters += 1

    await asyncio.gather(*(one(m) for m in targets))
    db.commit()


def _requested_letters(db: DB, rules: Rules, index: SponsorIndex, now: datetime) -> list[Match]:
    """Jobs where you tapped ✍️ Letter: rebuild them from the DB so a letter can be written."""
    out = []
    for uid in db.pending_letter_requests()[:10]:
        job, scored = db.get_job(uid), db.get_score(uid)
        if not job or not scored or db.get_letter(uid):
            continue
        cand = Candidate.of(job)
        rules.prefilter(cand, now)  # restores role family / dream flag
        cand.ind_sponsor = index.is_sponsor(job.company) if job.country == Country.NL else None
        out.append(
            Match(
                cand, JobAssessment.model_validate(scored[1]), scored[0], ["✍️ letter you asked for"]
            )
        )
    return out


# ---------------------------------------------------------------------------
# Entry point


async def run(
    root: Path,
    settings: Settings,
    profile: Profile,
    secrets: Secrets,
    companies: list[Company],
    db: DB,
    *,
    dry_run: bool = False,
    limit: int | None = None,
    only_sources: set[str] | None = None,
    letters: bool = True,
    console: Console | None = None,
    inbox_dir: Path | None = None,
    lookback_hours: int | None = None,
) -> RunStats:
    letters = letters and settings.letters_enabled
    console = console or Console()
    now = utcnow()
    stats = RunStats(countries=[c for c in Country if c in settings.countries])
    run_id = db.start_run(dry_run)
    last = db.last_success_started_at()
    since = (
        last - timedelta(hours=settings.lookback_margin_hours)
        if last
        else now - timedelta(hours=settings.first_run_lookback_hours)
    )
    if lookback_hours:
        since = now - timedelta(hours=lookback_hours)
    claude = Claude(settings.llm, db, secrets.anthropic_api_key)
    out_dir = (
        root / "out" / now.astimezone(ZoneInfo(settings.notify.timezone)).strftime("%Y-%m-%d_%H%M")
    )
    ok = False
    try:
        async with make_client() as http:
            if dry_run:
                notifier: TelegramNotifier | ConsoleNotifier = ConsoleNotifier(console, letters)
            else:
                if not (secrets.telegram_bot_token and secrets.telegram_chat_id):
                    raise RuntimeError(
                        "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID missing (or use --dry-run)"
                    )
                tg = Telegram(http, secrets.telegram_bot_token, secrets.telegram_chat_id)
                notifier = TelegramNotifier(tg, db, letters)
                try:
                    if inbox_dir:  # taps arrive through the webhook (instant.py)
                        stats.feedback, stats.inbox_files = ingest_inbox(Inbox(inbox_dir), db)
                    else:
                        stats.feedback = await ingest_feedback(tg, db)
                except Exception as exc:
                    stats.problems.append(f"reading Telegram taps: {short_error(exc)}")

            console.log(f"Collecting jobs posted since {since:%Y-%m-%d %H:%M} UTC …")
            ctx = SourceContext(settings, secrets, http, since, now, companies, db)
            sources, jobs = await _collect(ctx, only_sources, stats)
            for r in stats.sources:
                state = r.skipped and f"skipped ({r.skipped})" or r.error or f"{len(r.jobs)} jobs"
                console.log(f"  {r.name:14} {state}  {'; '.join(r.warnings[:2])}")

            rules = Rules(settings, profile)
            kept = await _filter_new(jobs, sources, ctx, rules, db, now, stats)
            console.log(
                f"New {stats.new} · filtered {stats.filtered} · duplicates {stats.duplicates} · passed {stats.passed} · waiting for text {stats.waiting}"
            )

            ind_status = await sync_ind_register(http, db, now)
            index = SponsorIndex(db.ind_norms())
            if not index:
                stats.problems.append(f"IND register unavailable ({ind_status})")

            kept_uids = {c.job.uid for c in kept}
            pool = kept + [
                Candidate.of(j)
                for j in db.queued_jobs(settings.thresholds.max_age_days)
                if j.uid not in kept_uids
            ]
            for cand in pool:
                if cand.role_family is None:
                    rules.prefilter(cand, now)  # restores role family / dream flag for queued jobs
                if cand.job.country == Country.NL:
                    cand.ind_sponsor = index.is_sponsor(cand.job.company)
                rules.prerank(cand, now)
            pool.sort(key=lambda c: c.prerank, reverse=True)
            cap = (
                settings.thresholds.max_scored_per_run
                if limit is None
                else min(limit, settings.thresholds.max_scored_per_run)
            )

            matches: list[Match] = []
            if pool and cap > 0:
                if not secrets.anthropic_api_key:
                    raise RuntimeError("ANTHROPIC_API_KEY missing")
                scorer = Scorer(claude, settings, profile, db.feedback_examples())
                console.log(
                    f"Scoring {min(cap, len(pool))} of {len(pool)} candidates with {settings.llm.score_model} …"
                )
                matches = await _score(pool[:cap], scorer, settings, profile, db, now, stats)
            if matches:
                sent = [Candidate.of(j) for j in db.sent_jobs()]
                merged = await Merger(claude).merge(matches, sent, now)
                matches = merged.kept
                for m, original in merged.repeats:
                    db.update_job(m.uid, status=DUPLICATE, reason=f"same job as {original}")
                stats.merged = len(merged.repeats)
                if merged.problem:
                    stats.problems.append(f"merging repeats: {short_error(merged.problem)}")
                db.commit()

            tops = [m for m in matches if m.score >= settings.thresholds.top]
            all_goods = [m for m in matches if m.score < settings.thresholds.top]
            goods: list[Match] = []
            for ms in by_country(all_goods).values():
                goods += ms[: settings.notify.max_digest_items]
                for m in ms[settings.notify.max_digest_items :]:
                    db.update_job(m.uid, status=LOW, reason="digest list was full")
            requested = _requested_letters(db, rules, index, now) if letters and not dry_run else []
            if letters and (tops or requested):
                writer = LetterWriter(claude, settings, profile)
                n = (
                    settings.thresholds.max_letters_per_run
                    if limit is None
                    else min(limit, settings.thresholds.max_letters_per_run)
                )
                console.log(f"Writing {min(n, len(tops)) + len(requested)} cover letters …")
                await _write_letters(tops[:n] + requested, writer, profile, out_dir, now, db, stats)
                db.mark_letter_requests_done([m.uid for m in requested])

            for m in requested:
                await notifier.top(m, now)
                db.update_job(m.uid, status=TOP)
            top_groups, good_groups = by_country(tops), by_country(goods)
            for country in stats.countries:
                c_tops, c_goods = top_groups.get(country, []), good_groups.get(country, [])
                stats.country_top[country] = len(c_tops)
                stats.country_good[country] = len(c_goods)
                if c_tops:  # the list of good matches already names its country
                    await notifier.country(country, len(c_tops), len(c_goods))
                for m in c_tops:
                    await notifier.top(m, now)
                    db.update_job(m.uid, status=TOP)
                if c_goods:
                    await notifier.digest(c_goods, now)
                    for m in c_goods:
                        db.update_job(m.uid, status=DIGEST)
                db.commit()  # what was sent stays recorded even if a later message fails
            stats.top, stats.digest = len(tops), len(goods)
            db.commit()

            stats.cost = claude.run_cost
            spent, budget = claude.month_spend(), settings.llm.monthly_budget_usd
            if spent >= 0.8 * budget and not any("budget" in a for a in stats.alerts):
                stats.alert(
                    f"Claude spend this month is ${spent:.2f} of your ${budget:.0f} budget."
                )
            if (
                settings.notify.summary == "always"
                or tops
                or goods
                or stats.problems
                or stats.alerts
            ):
                local = datetime.now(ZoneInfo(settings.notify.timezone)).strftime("%a %d %b, %H:%M")
                await notifier.summary(
                    summary_html(
                        stats, local, claude.month_spend(), settings.llm.monthly_budget_usd
                    )
                )
        ok = True
    except Exception as exc:
        if not dry_run:
            await send_crash_alert(secrets, exc)
        raise
    finally:
        stats.cost = claude.run_cost
        db.prune(settings.prune_after_days)
        db.finish_run(run_id, ok, stats.to_dict(), stats.cost)
    return stats


async def send_crash_alert(secrets: Secrets, exc: BaseException) -> None:
    """Best effort: tell you on Telegram that a run crashed (the scheduled run also shows as failed)."""
    if not (secrets.telegram_bot_token and secrets.telegram_chat_id):
        return
    text = (
        "❗ <b>Job Radar run failed</b>\n"
        f"{html.escape(short_error(exc))}\n"
        "Nothing was lost: unsent jobs are retried on the next run."
    )
    try:
        async with make_client() as http:
            await Telegram(http, secrets.telegram_bot_token, secrets.telegram_chat_id).send_message(
                text
            )
    except Exception:
        pass
