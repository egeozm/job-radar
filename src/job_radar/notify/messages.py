"""Message texts and inline keyboards (Telegram HTML), shared by the Telegram and console notifiers."""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..apply_links import BUTTON_HINT, best_apply_link
from ..filters import Candidate
from ..llm.schemas import JobAssessment
from ..models import Country

SOURCE_LABELS = {
    "linkedin": "LinkedIn",
    "indeed": "Indeed",
    "glassdoor": "Glassdoor",
    "adzuna": "Adzuna",
    "jooble": "Jooble",
    "google_jobs": "Google Jobs",
    "kariyer": "Kariyer.net",
    "platsbanken": "Platsbanken",
    "greenhouse": "career page",
    "lever": "career page",
    "ashby": "career page",
    "smartrecruiters": "career page",
    "recruitee": "career page",
    "workable": "career page",
    "workday": "career page",
}
WORK_MODE = {"onsite": "On-site", "hybrid": "Hybrid", "remote": "Remote", "unknown": ""}

# Callback data codes (Telegram limits callback_data to 64 bytes): "<code>:<uid>"
APPLIED, LIKE, DISLIKE, LETTER = "a", "l", "d", "w"
ACTIONS = {APPLIED: "applied", LIKE: "like", DISLIKE: "dislike", LETTER: "letter"}


@dataclass
class Match:
    cand: Candidate
    assessment: JobAssessment
    score: int
    notes: list[str] = field(default_factory=list)
    letter_text: str | None = None
    letter_tips: list[str] = field(default_factory=list)
    letter_flagged: bool = False
    pdf_path: Any = None  # Path | None
    permit: str | None = None  # work-permit flag (scoring.permit_flag)

    @property
    def uid(self) -> str:
        return self.cand.job.uid


def esc(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def age_text(hours: float | None) -> str:
    if hours is None:
        return "date unknown"
    if hours < 1:
        return "just posted"
    if hours < 24:
        return f"{hours:.0f}h ago"
    return f"{hours / 24:.0f}d ago"


def score_emoji(score: int) -> str:
    return "🔥" if score >= 85 else "🎯" if score >= 75 else "✅"


def short_location(location: str) -> str:
    parts = [p.strip() for p in location.replace("/", ",").split(",") if p.strip()]
    return ", ".join(parts[:2]) if parts else "location n/a"


def by_country(items: list[Match]) -> dict[Country, list[Match]]:
    """Group matches by country, in the order of `Country` (Turkey first)."""
    groups = {c: [m for m in items if m.cand.job.country == c] for c in Country}
    return {c: ms for c, ms in groups.items() if ms}


def country_header_html(country: Country, tops: int, goods: int) -> str:
    counts = [f"{tops} top match{'es' if tops != 1 else ''}"] if tops else []
    counts += [f"{goods} good match{'es' if goods != 1 else ''}"] if goods else []
    return f"{country.flag} <b>{country.label.upper()}</b> · {' · '.join(counts)}"


def card_html(m: Match, now: datetime, letters: bool = True) -> str:
    job, a, s = m.cand.job, m.assessment, m.assessment.subscores
    badges = [
        f"🕒 {age_text(job.age_hours(now))}",
        f"via {SOURCE_LABELS.get(job.source, job.source)}",
    ]
    if m.cand.ind_sponsor:
        badges.append("🛂 IND sponsor")
    if a.posting_language == "tr":
        badges.append("🇹🇷 Turkish posting")
    where = " · ".join(
        x for x in (esc(short_location(job.location)), WORK_MODE.get(a.work_mode, "")) if x
    )
    flag = f"{job.country.flag} " if job.country else ""
    lines = [
        f"{flag}{score_emoji(m.score)} <b>{m.score}</b>/100 · <b>{esc(job.title)}</b>",
        f"🏢 {esc(job.company)} · {where}",
        " · ".join(badges),
        f"📊 skills {s.skills} · level {s.level} · role {s.role} · logistics {s.logistics}",
        f"💬 {esc(a.why)}",
    ]
    if m.permit:
        lines.append(esc(m.permit))
    if a.matched_skills:
        lines.append(f"✅ {esc(', '.join(a.matched_skills[:6]))}")
    if a.missing_skills:
        lines.append(f"➖ {esc(', '.join(a.missing_skills[:4]))}")
    flags = list(a.red_flags) + list(m.cand.notes)
    if flags:
        lines.append(f"⚠️ {esc('; '.join(flags[:5]))}")
    if m.notes:
        lines.append(f"<i>{esc(', '.join(m.notes))}</i>")
    if m.letter_tips:
        lines.append("🧩 <b>CV tips:</b>\n" + "\n".join(f"• {esc(t)}" for t in m.letter_tips[:3]))
    if m.letter_flagged:
        lines.append(
            "❗ The letter has a claim I couldn't match to your CV: check it before sending."
        )
    elif letters and m.letter_text is None:
        lines.append("✍️ No letter yet: tap ✍️ Letter to get one.")
    return "\n".join(lines)


def card_keyboard(m: Match, letters: bool = True) -> list[list[dict[str, str]]]:
    link = best_apply_link(m.cand.job)
    rows = [[{"text": f"⚡ Quick apply ({BUTTON_HINT[link.kind]})", "url": link.url}]]
    actions = [
        {"text": "✅ Applied", "callback_data": f"{APPLIED}:{m.uid}"},
        {"text": "👍", "callback_data": f"{LIKE}:{m.uid}"},
        {"text": "👎", "callback_data": f"{DISLIKE}:{m.uid}"},
    ]
    if letters and m.letter_text is None:
        actions.insert(1, {"text": "✍️ Letter", "callback_data": f"{LETTER}:{m.uid}"})
    rows.append(actions)
    return rows


def digest_html(items: list[Match], now: datetime, letters: bool = True) -> str:
    """One country's good matches."""
    country = items[0].cand.job.country
    where = f"{country.flag} <b>{country.label}</b> · " if country else ""
    hint = "⚡ opens the application" + (", ✍️ writes a letter" if letters else "")
    lines = [f"📋 {where}<b>Good matches</b> ({len(items)}) · {hint}"]
    for i, m in enumerate(items, 1):
        job = m.cand.job
        extra = " · 🛂" if m.cand.ind_sponsor else ""
        lines.append(
            f"\n{i}. <b>{m.score}</b> · {esc(job.title)} · <b>{esc(job.company)}</b>\n"
            f"   {esc(short_location(job.location))} · {age_text(job.age_hours(now))}{extra}\n"
            f"   <i>{esc(m.assessment.why)}</i>" + (f"\n   {esc(m.permit)}" if m.permit else "")
        )
    return "\n".join(lines)


def digest_keyboard(items: list[Match], letters: bool = True) -> list[list[dict[str, str]]]:
    rows = []
    for i, m in enumerate(items, 1):
        row = [{"text": f"⚡ Apply {i}", "url": best_apply_link(m.cand.job).url}]
        if letters:
            row.append({"text": f"✍️ Letter {i}", "callback_data": f"{LETTER}:{m.uid}"})
        row.append({"text": f"👎 {i}", "callback_data": f"{DISLIKE}:{m.uid}"})
        rows.append(row)
    return rows


def summary_html(stats: Any, now_local: str, month_spend: float, budget: float) -> str:
    def src_line(r: Any) -> str:
        if r.skipped:
            return f"{r.name} — {r.skipped}"
        if r.error:
            return f"{r.name} ✗ {r.error}"
        warn = f" ⚠{len(r.warnings)}" if r.warnings else ""
        return f"{r.name} {len(r.jobs)} ✓{warn}"

    hits = [c for c in stats.countries if stats.country_top[c] or stats.country_good[c]]
    country_lines = [
        f"{c.flag} {c.label}: {stats.country_top[c]} top · {stats.country_good[c]} good"
        for c in hits
    ]
    if hits and len(hits) < len(stats.countries):
        country_lines.append(
            "Nothing in " + " ".join(c.flag for c in stats.countries if c not in hits)
        )
    lines = [f"❗ <b>{esc(a)}</b>" for a in getattr(stats, "alerts", [])]
    lines += [
        f"🛰 <b>Job Radar</b> · {esc(now_local)}",
        f"📥 fetched {stats.fetched} · new {stats.new} · passed filters {stats.passed} · scored {stats.scored}",
        f"📨 sent {stats.top} top · {stats.digest} good"
        + (f" · {stats.letters} letters" if stats.letters else ""),
        *country_lines,
        "🔌 " + esc(" · ".join(src_line(r) for r in stats.sources)),
        f"💶 Claude ${stats.cost:.2f} this run · ${month_spend:.2f} / ${budget:.0f} this month",
    ]
    if stats.merged:
        lines.append(f"🔁 {stats.merged} repeats of the same job left out")
    if stats.waiting:
        lines.append(f"⏳ {stats.waiting} jobs wait for their full text (next run)")
    if stats.feedback:
        lines.append(f"🗳 {stats.feedback} button taps recorded")
    problems = list(stats.problems)
    for r in stats.sources:
        problems += [f"{r.name}: {w}" for w in r.warnings[:2]]
    if problems:
        lines.append("⚠️ " + esc("; ".join(problems[:6])))
    if not stats.top and not stats.digest:
        lines.append("Nothing new above your thresholds this time.")
    return "\n".join(lines)
