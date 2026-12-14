"""Instant button taps: a small HTTP endpoint for Telegram's webhook (a Cloud Run service).

Telegram sends every tap here the moment you press a button:
- ✍️ Letter: the cover letter is written and sent right away (card + letter + PDF, ~1 minute).
- ✅ / 👍 / 👎: acknowledged at once and marked on the message.

Every tap is also saved as a small JSON file in an *inbox* folder in the state bucket. The next
scheduled run records those files in jobs.db (letters, feedback, Claude spend) and then deletes
them. This service only ever reads a copy of jobs.db, so it can never clash with a running hunt.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import shutil
import tempfile
import traceback
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from .config import Profile, Secrets, Settings
from .db import DB, TOP
from .enrich import SponsorIndex
from .filters import Candidate, Rules
from .http import make_client, short_error
from .llm.client import Claude
from .llm.schemas import JobAssessment
from .llm.writer import LetterWriter
from .models import Country, utcnow
from .notify.messages import Match
from .notify.telegram import Telegram, mark_pressed, parse_tap
from .render import render_letter_pdf

TOASTS = {
    "letters_off": "Cover letters are switched off for now.",
    "letter": "✍️ Writing your cover letter… it arrives in about a minute.",
    "applied": "✅ Marked as applied",
    "like": "👍 Noted. Scoring will learn from this.",
    "dislike": "👎 Noted. Scoring will learn from this.",
}
STALE_WORKING = timedelta(minutes=15)  # a tap still "working" after this is treated as finished


# ---------------------------------------------------------------------------
# Inbox: one JSON file per tap, in the state bucket


class Inbox:
    def __init__(self, path: Path):
        self.path = path

    def _file(self, update_id: int) -> Path:
        return self.path / f"{int(update_id)}.json"

    def has(self, update_id: int) -> bool:
        return self._file(update_id).exists()

    def write(self, update_id: int, record: dict[str, Any]) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        tmp = self.path / f".{int(update_id)}.tmp"
        tmp.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self._file(update_id))

    def items(self) -> list[tuple[Path, dict[str, Any]]]:
        if not self.path.is_dir():
            return []
        out = []
        for p in sorted(self.path.glob("*.json")):
            try:
                out.append((p, json.loads(p.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
        return out


def ingest_inbox(inbox: Inbox, db: DB, now: datetime | None = None) -> tuple[int, list[Path]]:
    """Record taps the webhook saved. Returns (count, files to delete once jobs.db is saved)."""
    now = now or utcnow()
    done: list[Path] = []
    count = 0
    for path, rec in inbox.items():
        at = datetime.fromisoformat(rec["at"])
        if rec.get("state") != "done" and now - at < STALE_WORKING:
            continue  # the webhook is still writing this letter
        uid, action = rec["uid"], rec["action"]
        db.add_feedback(uid, action, at)
        if action == "letter" and rec.get("letter_status") in ("sent", "missing"):
            letter = rec.get("letter")
            if letter and not db.get_letter(uid):
                db.save_letter(
                    uid,
                    letter["language"],
                    letter["text"],
                    json.loads(letter.get("tips_json") or "[]"),
                    bool(letter.get("flagged")),
                    letter.get("model") or "",
                )
            if rec.get("card_message_id"):
                db.record_notification(uid, "card", rec["card_message_id"])
                db.update_job(uid, status=TOP)
            db.mark_letter_requests_done([uid])  # "failed" stays pending: the run writes it
        for u in rec.get("usage", []):
            db.log_usage(
                u["purpose"],
                u["model"],
                u["input_tokens"],
                u["output_tokens"],
                u["cache_read_tokens"],
                u["cache_write_tokens"],
                u["cost_usd"],
            )
        count += 1
        done.append(path)
    db.commit()
    return count, done


# ---------------------------------------------------------------------------
# Handling one tap


async def write_letter_now(
    uid: str,
    *,
    settings: Settings,
    profile: Profile,
    secrets: Secrets,
    db_path: Path,
    tg: Telegram,
    now: datetime,
) -> dict[str, Any]:
    """Write (or re-send) the letter for one job and send it. Returns details for the inbox."""
    # Imported here: pipeline imports this module.
    from .pipeline import RunStats, TelegramNotifier, _write_letters

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "jobs.db"
        if db_path.exists():
            shutil.copyfile(db_path, copy)
        db = DB(copy)
        try:
            job, scored = db.get_job(uid), db.get_score(uid)
            if not job or not scored:
                await tg.send_message(
                    "✍️ That job is no longer in the database, so no letter was written."
                )
                return {"letter_status": "missing"}
            cand = Candidate.of(job)
            Rules(settings, profile).prefilter(cand, now)  # restores role family / dream flag
            if job.country == Country.NL:
                cand.ind_sponsor = SponsorIndex(db.ind_norms()).is_sponsor(job.company)
            m = Match(
                cand,
                JobAssessment.model_validate(scored[1]),
                scored[0],
                ["✍️ letter you asked for"],
            )
            out_dir = Path(tmp) / "out"
            started = utcnow()
            existing = db.get_letter(uid)
            stats = RunStats()
            if existing:  # tapped again: send the letter we already have
                m.letter_text = existing["text"]
                m.letter_tips = json.loads(existing["tips_json"] or "[]")
                m.letter_flagged = bool(existing["flagged"])
                m.pdf_path = render_letter_pdf(
                    existing["text"], profile, job, out_dir, existing["language"]
                )
            else:
                claude = Claude(settings.llm, db, secrets.anthropic_api_key)
                writer = LetterWriter(claude, settings, profile)
                await _write_letters([m], writer, profile, out_dir, now, db, stats)
            if not m.letter_text:
                why = "; ".join(stats.alerts + stats.problems) or "unknown error"
                await tg.send_message(
                    f"❗ Couldn't write that letter right now ({why[:300]}). "
                    "It will be tried again on the next scheduled run."
                )
                return {"letter_status": "failed", "error": why[:500]}
            await TelegramNotifier(tg, db).top(m, now)
            row = db.get_letter(uid)
            usage = [
                dict(r)
                for r in db.conn.execute(
                    "SELECT purpose, model, input_tokens, output_tokens, cache_read_tokens, "
                    "cache_write_tokens, cost_usd FROM llm_usage WHERE at >= ?",
                    (started.isoformat(),),
                )
            ]
            return {
                "letter_status": "sent",
                "letter": dict(row) if row else None,
                "card_message_id": db.card_message_id(uid),
                "usage": usage,
            }
        finally:
            db.close()


async def handle_update(
    update: dict[str, Any],
    *,
    settings: Settings,
    profile: Profile,
    secrets: Secrets,
    state_dir: Path,
    inbox: Inbox,
) -> str:
    """Handle one Telegram update. Returns a short description for the log."""
    update_id = int(update.get("update_id", 0))
    if inbox.has(update_id):
        return f"{update_id}: duplicate delivery, ignored"
    async with make_client() as http:
        tg = Telegram(http, secrets.telegram_bot_token or "", secrets.telegram_chat_id)
        tap = parse_tap(update, tg.chat_id)
        cq = update.get("callback_query") or {}
        if not tap:
            if cq.get("id"):
                await tg.answer_callback(cq["id"])
            return f"{update_id}: not a tap from your chat"
        action, uid, message = tap
        if action == "letter" and not settings.letters_enabled:  # an old message's ✍️ button
            await tg.answer_callback(cq["id"], TOASTS["letters_off"])
            return f"{update_id}: letter {uid} ignored, letters are off"
        now = utcnow()
        record: dict[str, Any] = {
            "update_id": update_id,
            "uid": uid,
            "action": action,
            "at": now.isoformat(),
            "state": "working",
        }
        inbox.write(update_id, record)  # first, so a re-delivery while we work is ignored
        await tg.answer_callback(cq["id"], TOASTS[action])
        await mark_pressed(tg, message, cq.get("data") or "")
        if action == "letter":
            try:
                record.update(
                    await write_letter_now(
                        uid,
                        settings=settings,
                        profile=profile,
                        secrets=secrets,
                        db_path=state_dir / "jobs.db",
                        tg=tg,
                        now=now,
                    )
                )
            except Exception as exc:
                record.update({"letter_status": "failed", "error": short_error(exc)})
                try:
                    await tg.send_message(
                        "❗ Couldn't write that letter right now. "
                        "It will be tried again on the next scheduled run."
                    )
                except Exception:
                    pass
        record["state"] = "done"
        inbox.write(update_id, record)
        return f"{update_id}: {action} {uid} {record.get('letter_status', '')}".strip()


# ---------------------------------------------------------------------------
# HTTP server (stdlib; Cloud Run runs one request at a time)


def serve(
    *,
    settings: Settings,
    profile: Profile,
    secrets: Secrets,
    state_dir: Path,
    port: int,
    webhook_secret: str,
) -> None:
    inbox = Inbox(state_dir / "inbox")

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: bytes = b"ok") -> None:
            self.send_response(code)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # health check
            self._reply(200)

        def do_POST(self) -> None:
            given = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
            if not webhook_secret or not hmac.compare_digest(given, webhook_secret):
                self._reply(403, b"forbidden")
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                update = json.loads(self.rfile.read(length) or b"{}")
                result = asyncio.run(
                    handle_update(
                        update,
                        settings=settings,
                        profile=profile,
                        secrets=secrets,
                        state_dir=state_dir,
                        inbox=inbox,
                    )
                )
                print(result, flush=True)
            except Exception:
                traceback.print_exc()
            self._reply(200)  # always 200: Telegram would otherwise re-send the same tap

        def log_message(self, format: str, *args: Any) -> None:
            pass  # keep logs to one line per tap

    print(f"Listening for Telegram taps on port {port}", flush=True)
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()


def webhook_secret_from_env() -> str:
    return os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
