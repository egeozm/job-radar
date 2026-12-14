"""Command line: job-radar init | run | serve | webhook | doctor | telegram-setup | discover-ats | sync-profile | stats."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import typer
import yaml
from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from . import pipeline
from .config import (
    Company,
    Secrets,
    load_companies,
    load_profile,
    load_settings,
    profile_path,
    project_root,
    save_companies,
)
from .db import DB
from .http import make_client, request, short_error

app = typer.Typer(
    help="Job Radar: junior AI/ML, data & software jobs in seven countries, scored by Claude, sent to Telegram.",
    no_args_is_help=True,
    add_completion=False,
)
console = Console()


def _root() -> Path:
    root = project_root()
    load_dotenv(root / ".env")
    return root


def _db_path(root: Path, dry_run: bool = False) -> Path:
    real = root / "data" / "jobs.db"
    if not dry_run:
        return real
    dry = (
        root / "data" / "dry-run.db"
    )  # dry runs work on a copy, so they never hide jobs from real runs
    dry.parent.mkdir(parents=True, exist_ok=True)
    if real.exists():
        shutil.copyfile(real, dry)
    elif dry.exists():
        dry.unlink()
    return dry


# ---------------------------------------------------------------------------


@app.command()
def init(
    cv: Path = typer.Option(..., exists=True, readable=True, help="Your CV: PDF, .txt or .md"),
    force: bool = typer.Option(False, help="Overwrite an existing profile/profile.yaml"),
) -> None:
    """Draft profile/profile.yaml from your CV with Claude (review it afterwards)."""
    from .llm.client import Claude
    from .llm.profile_builder import draft_profile, profile_yaml, read_cv

    root = _root()
    target = profile_path(root)
    if target.exists() and not force:
        console.print(f"[yellow]{target} already exists. Use --force to redraft it.[/]")
        raise typer.Exit(1)
    settings, secrets = load_settings(root), Secrets.from_env()
    if not secrets.anthropic_api_key:
        console.print("[red]ANTHROPIC_API_KEY is not set (put it in .env).[/]")
        raise typer.Exit(1)
    text = read_cv(cv)
    target.parent.mkdir(parents=True, exist_ok=True)
    if cv.resolve() != (target.parent / f"cv{cv.suffix.lower()}").resolve():
        shutil.copyfile(cv, target.parent / f"cv{cv.suffix.lower()}")
    claude = Claude(settings.llm, None, secrets.anthropic_api_key)
    with console.status("Claude is reading your CV …"):
        draft = asyncio.run(draft_profile(claude, text, settings.llm.letter_model))
    target.write_text(profile_yaml(draft, text), encoding="utf-8")
    console.print(f"[green]Wrote {target}[/] (cost ${claude.run_cost:.3f})")
    console.print(
        f"  {draft.name} · {len(draft.skills)} skills · languages: "
        + ", ".join(f"{x.language} {x.level}" for x in draft.languages)
    )
    console.print("[bold]Next:[/] open profile/profile.yaml and fill the fields marked REVIEW.")


@app.command()
def run(
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print instead of sending (uses a copy of the DB)"
    ),
    limit: int | None = typer.Option(
        None, help="Score at most N jobs (and write at most N letters)"
    ),
    sources: str | None = typer.Option(None, help="Only these sources, comma-separated"),
    no_letters: bool = typer.Option(False, "--no-letters", help="Skip cover letters"),
    recheck: bool = typer.Option(
        False,
        "--recheck",
        help="Re-apply the filters to jobs they dropped earlier (after a rule change)",
    ),
    lookback_hours: int | None = typer.Option(
        None, help="Search this many hours back instead of since the last run"
    ),
) -> None:
    """Hunt once: collect, filter, score, write letters, notify."""
    root = _root()
    settings, profile, secrets = load_settings(root), load_profile(root), Secrets.from_env()
    db = DB(_db_path(root, dry_run))
    if recheck:
        console.print(f"Re-checking {db.forget_filtered()} jobs the filters dropped earlier.")
    try:
        stats = asyncio.run(
            pipeline.run(
                root,
                settings,
                profile,
                secrets,
                load_companies(root),
                db,
                dry_run=dry_run,
                limit=limit,
                only_sources=set(sources.split(",")) if sources else None,
                letters=not no_letters,
                lookback_hours=lookback_hours,
                console=console,
                inbox_dir=Path(inbox) if (inbox := os.environ.get("JOB_RADAR_INBOX")) else None,
            )
        )
    finally:
        db.close()
    if stats.inbox_files:  # deploy/run.sh deletes these once jobs.db is safely saved
        (root / "data" / "inbox-done.txt").write_text(
            "".join(f"{p}\n" for p in stats.inbox_files), encoding="utf-8"
        )
    console.print(
        f"[bold green]Done:[/] {stats.top} top · {stats.digest} good · {stats.letters} letters · "
        f"Claude ${stats.cost:.2f}"
    )
    if stats.drop_reasons:
        table = Table("why jobs were dropped", "count", title="Filters this run")
        for reason, n in stats.drop_reasons.most_common(8):
            table.add_row(reason, str(n))
        console.print(table)
    for p in stats.problems:
        console.print(f"[yellow]⚠ {p}[/]")


@app.command("discover-ats")
def discover_ats(
    seed: bool = typer.Option(
        False, help="Add new employers from config/companies.seed.yaml first"
    ),
    all_: bool = typer.Option(False, "--all", help="Re-verify employers that are already resolved"),
) -> None:
    """Find which job-board system each employer in config/companies.yaml uses."""
    from .sources.ats.discover import discover_all

    root = _root()
    companies = load_companies(root)
    if seed:
        seed_path = root / "config" / "companies.seed.yaml"
        known = {c.name for c in companies}
        for row in (yaml.safe_load(seed_path.read_text(encoding="utf-8")) or {}).get(
            "companies", []
        ):
            if row["name"] not in known:
                companies.append(Company.model_validate(row))

    async def go():
        async with make_client(timeout=20) as http:
            return await discover_all(http, companies, only_missing=not all_)

    with console.status(f"Checking {len(companies)} employers …"):
        results = asyncio.run(go())
    table = Table("employer", "board", "open jobs", "note", title="ATS discovery")
    for d in results:
        c = d.company
        board = (
            f"{c.ats}:{c.slug}"
            if c.slug
            else f"workday:{c.workday.host}/{c.workday.site}"
            if c.workday
            else "-"
        )
        table.add_row(c.name, board if d.found else "-", str(d.jobs) if d.jobs else "", d.note)
    console.print(table)
    save_companies([d.company for d in results], root)
    console.print(
        f"Saved config/companies.yaml ({sum(1 for d in results if d.company.ats)} with a board)"
    )


@app.command()
def serve(
    port: int = typer.Option(int(os.environ.get("PORT", "8080")), help="Port to listen on"),
    state_dir: Path = typer.Option(
        Path(os.environ.get("JOB_RADAR_STATE", "/state")),
        help="Folder holding jobs.db (read only) and the inbox/ of taps",
    ),
) -> None:
    """Instant button taps: receive Telegram's webhook and write letters right away (Cloud Run)."""
    from .instant import serve as run_server
    from .instant import webhook_secret_from_env

    root = _root()
    secret = webhook_secret_from_env()
    if not secret:
        console.print("[red]TELEGRAM_WEBHOOK_SECRET is not set.[/]")
        raise typer.Exit(1)
    run_server(
        settings=load_settings(root),
        profile=load_profile(root),
        secrets=Secrets.from_env(),
        state_dir=state_dir,
        port=port,
        webhook_secret=secret,
    )


@app.command()
def webhook(
    url: str | None = typer.Argument(
        None, help="HTTPS address of the `serve` endpoint; leave out to switch the webhook off"
    ),
) -> None:
    """Point the bot's button taps at the `serve` endpoint (or switch back to polling)."""
    from .instant import webhook_secret_from_env
    from .notify.telegram import Telegram

    _root()
    secrets = Secrets.from_env()
    secret = webhook_secret_from_env()
    if url and not secret:
        console.print("[red]Put TELEGRAM_WEBHOOK_SECRET in .env first.[/]")
        raise typer.Exit(1)

    async def go() -> dict:
        async with make_client() as http:
            tg = Telegram(http, secrets.telegram_bot_token or "", secrets.telegram_chat_id)
            if url:
                await tg.set_webhook(url, secret)
            else:
                await tg.delete_webhook()
            return await tg.call("getWebhookInfo")

    info = asyncio.run(go())
    console.print(
        f"Webhook: {info.get('url') or 'off (runs read taps with getUpdates)'} · "
        f"pending taps: {info.get('pending_update_count', 0)}"
        + (f" · last error: {info['last_error_message']}" if info.get("last_error_message") else "")
    )


@app.command("telegram-setup")
def telegram_setup() -> None:
    """Find your chat id after you sent /start to the bot, save it to .env and send a test message."""
    from .notify.telegram import Telegram

    root = _root()
    secrets = Secrets.from_env()
    if not secrets.telegram_bot_token:
        console.print(
            "[red]Put TELEGRAM_BOT_TOKEN in .env first (create a bot with @BotFather).[/]"
        )
        raise typer.Exit(1)

    async def go():
        async with make_client() as http:
            tg = Telegram(http, secrets.telegram_bot_token, None)
            me = await tg.get_me()
            chats = {}
            for u in await tg.get_updates():
                chat = (u.get("message") or {}).get("chat") or {}
                if chat.get("type") == "private":
                    chats[str(chat["id"])] = chat.get("username") or chat.get("first_name") or "?"
            if len(chats) == 1:
                tg.chat_id = next(iter(chats))
                await tg.send_message(
                    "✅ <b>Job Radar is connected.</b>\nYou'll get matches here four times a day: a card per top "
                    "match with ⚡ Quick apply, the cover letter and its PDF, plus a list of good matches."
                )
            return me, chats

    me, chats = asyncio.run(go())
    if not chats:
        console.print(
            f"Open Telegram, send [bold]/start[/] to @{me['username']}, then run this again."
        )
        raise typer.Exit(1)
    if len(chats) > 1:
        console.print(
            f"Several chats wrote to the bot: {chats}. Put the right id in TELEGRAM_CHAT_ID."
        )
        raise typer.Exit(1)
    chat_id = next(iter(chats))
    env = root / ".env"
    lines = env.read_text(encoding="utf-8").splitlines() if env.exists() else []
    lines = [ln for ln in lines if not ln.startswith("TELEGRAM_CHAT_ID=")] + [
        f"TELEGRAM_CHAT_ID={chat_id}"
    ]
    env.write_text("\n".join(lines) + "\n", encoding="utf-8")
    console.print(
        f"[green]Saved TELEGRAM_CHAT_ID for {chats[chat_id]} in .env and sent a test message.[/]"
    )


@app.command("sync-profile")
def sync_profile() -> None:
    """Upload profile/profile.yaml to the GitHub Actions secret PROFILE_YAML (needs the gh CLI)."""
    root = _root()
    path = profile_path(root)
    load_profile(root)  # validates
    gh = shutil.which("gh")
    if not gh:
        console.print("[red]The GitHub CLI (gh) is not installed.[/]")
        raise typer.Exit(1)
    subprocess.run(
        [gh, "secret", "set", "PROFILE_YAML"], input=path.read_bytes(), check=True, cwd=root
    )
    console.print("[green]PROFILE_YAML updated on GitHub.[/]")


@app.command()
def stats() -> None:
    """Funnel, recent runs and Claude spend."""
    root = _root()
    db = DB(_db_path(root))
    try:
        funnel = db.funnel()
        console.print("Jobs by status: " + ", ".join(f"{k} {v}" for k, v in sorted(funnel.items())))
        console.print(f"Claude spend this month: ${db.month_spend():.2f}")
        rows = db.conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 8").fetchall()
        table = Table(
            "started (UTC)", "ok", "dry", "fetched", "new", "scored", "top", "good", "letters", "$"
        )
        for r in rows:
            s = json.loads(r["stats_json"] or "{}")
            table.add_row(
                (r["started_at"] or "")[:16],
                "✓" if r["ok"] else "✗",
                "y" if r["dry_run"] else "",
                *(
                    str(s.get(k, ""))
                    for k in ("fetched", "new", "scored", "top", "digest", "letters")
                ),
                f"{r['cost_usd']:.2f}",
            )
        console.print(table)
        fb = db.conn.execute("SELECT action, COUNT(*) n FROM feedback GROUP BY action").fetchall()
        if fb:
            console.print("Your taps: " + ", ".join(f"{r['action']} {r['n']}" for r in fb))
    finally:
        db.close()


@app.command()
def doctor() -> None:
    """Check settings, profile, keys and every source."""
    root = _root()
    table = Table("check", "status", "detail", title="Job Radar doctor")

    def add(name: str, ok: bool | None, detail: str) -> None:
        table.add_row(
            name, {True: "[green]OK[/]", False: "[red]FAIL[/]", None: "[yellow]—[/]"}[ok], detail
        )

    try:
        settings = load_settings(root)
        add(
            "settings",
            True,
            f"{len(settings.roles)} role families, countries {', '.join(settings.countries)}",
        )
    except Exception as exc:
        add("settings", False, short_error(exc))
        console.print(table)
        raise typer.Exit(1) from exc
    try:
        profile = load_profile(root)
        missing = [k for k in ("needs_sponsorship_nl",) if getattr(profile, k) is None]
        add(
            "profile",
            not missing and bool(profile.cv_text),
            f"{profile.name or '?'} · {len(profile.skills)} skills · CV {len(profile.cv_text)} chars"
            + (f" · fill in: {', '.join(missing)}" if missing else ""),
        )
    except Exception as exc:
        add("profile", False, short_error(exc))
    companies = load_companies(root)
    add(
        "employers",
        bool(companies),
        f"{sum(1 for c in companies if c.ats)} of {len(companies)} with a job board",
    )
    from .render import find_fonts

    fonts = find_fonts()
    add(
        "PDF font",
        fonts is not None,
        fonts[0] if fonts else "no Unicode font found (Turkish letters degrade)",
    )
    secrets = Secrets.from_env()

    async def go():
        from anthropic import AsyncAnthropic

        from .notify.telegram import Telegram
        from .sources.linkedin import SEARCH_URL

        async with make_client() as http:
            if secrets.anthropic_api_key:
                try:
                    m = await AsyncAnthropic(api_key=secrets.anthropic_api_key).models.retrieve(
                        settings.llm.score_model
                    )
                    add("Claude API", True, f"{m.id} reachable")
                except Exception as exc:
                    add("Claude API", False, short_error(exc))
            else:
                add("Claude API", False, "ANTHROPIC_API_KEY not set")
            if secrets.telegram_bot_token:
                try:
                    me = await Telegram(http, secrets.telegram_bot_token, None).get_me()
                    add(
                        "Telegram",
                        bool(secrets.telegram_chat_id),
                        f"@{me['username']}"
                        + ("" if secrets.telegram_chat_id else " · run `job-radar telegram-setup`"),
                    )
                except Exception as exc:
                    add("Telegram", False, short_error(exc))
            else:
                add("Telegram", False, "TELEGRAM_BOT_TOKEN not set")
            r = await request(
                http,
                "GET",
                SEARCH_URL,
                params={"keywords": "data scientist", "location": "Netherlands", "f_E": "2"},
                retries=0,
            )
            add("LinkedIn", r.status_code == 200, f"HTTP {r.status_code}")
            if secrets.adzuna_app_id and secrets.adzuna_app_key:
                r = await request(
                    http,
                    "GET",
                    "https://api.adzuna.com/v1/api/jobs/nl/search/1",
                    params={
                        "app_id": secrets.adzuna_app_id,
                        "app_key": secrets.adzuna_app_key,
                        "results_per_page": 1,
                        "what": "data",
                    },
                    retries=0,
                )
                add("Adzuna", r.status_code == 200, f"HTTP {r.status_code}")
            else:
                add("Adzuna", None, "no key (optional)")
            for country in settings.countries:
                key = secrets.jooble_key(country)
                if not key:
                    add(f"Jooble {country.value}", None, "no key (optional)")
                    continue
                host = (settings.source("jooble").opt("hosts", {}) or {}).get(
                    country.value, "jooble.org"
                )
                r = await request(
                    http,
                    "POST",
                    f"https://{host}/api/{key}",
                    json={
                        "keywords": "data",
                        "location": settings.countries[country].jooble_location,
                    },
                    retries=0,
                )
                n = len(r.json().get("jobs", [])) if r.status_code == 200 else 0
                add(
                    f"Jooble {country.value}",
                    r.status_code == 200,
                    f"HTTP {r.status_code}, {n} jobs",
                )
            if secrets.serpapi_key:
                r = await request(
                    http,
                    "GET",
                    "https://serpapi.com/account.json",
                    params={"api_key": secrets.serpapi_key},
                    retries=0,
                )
                left = r.json().get("total_searches_left") if r.status_code == 200 else None
                add(
                    "SerpAPI (Google Jobs)",
                    r.status_code == 200,
                    f"{left} searches left this month",
                )
            else:
                add("SerpAPI (Google Jobs)", None, "no key (optional)")
            if secrets.apify_token:
                r = await request(
                    http,
                    "GET",
                    "https://api.apify.com/v2/users/me",
                    headers={"Authorization": f"Bearer {secrets.apify_token}"},
                    retries=0,
                )
                add("Apify (Kariyer.net)", r.status_code == 200, f"HTTP {r.status_code}")
            else:
                add("Apify (Kariyer.net)", None, "no key (optional)")

    asyncio.run(go())
    console.print(table)


if __name__ == "__main__":
    app()
