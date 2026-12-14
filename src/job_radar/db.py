"""SQLite state: seen jobs, scores, letters, notifications, feedback, runs, spend, IND register."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .models import Job, utcnow

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    uid TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    title TEXT,
    title_norm TEXT,
    company TEXT,
    company_norm TEXT,
    country TEXT,
    url TEXT,
    first_seen_at TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT,
    lang TEXT,
    score INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0,
    job_json TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_company ON jobs(company_norm, country);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);

CREATE TABLE IF NOT EXISTS scores (
    uid TEXT PRIMARY KEY,
    model TEXT,
    score INTEGER,
    assessment_json TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS letters (
    uid TEXT PRIMARY KEY,
    language TEXT,
    text TEXT,
    tips_json TEXT,
    flagged INTEGER NOT NULL DEFAULT 0,
    model TEXT,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT,
    kind TEXT,
    message_id INTEGER,
    sent_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_notifications_uid ON notifications(uid);

CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    uid TEXT,
    action TEXT,
    at TEXT,
    processed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT,
    finished_at TEXT,
    ok INTEGER NOT NULL DEFAULT 0,
    dry_run INTEGER NOT NULL DEFAULT 0,
    stats_json TEXT,
    cost_usd REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS llm_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT,
    purpose TEXT,
    model TEXT,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    cost_usd REAL
);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS ind_sponsors (name TEXT, norm TEXT, kvk TEXT);
CREATE INDEX IF NOT EXISTS idx_ind_norm ON ind_sponsors(norm);
"""

# Job statuses
FILTERED = "filtered"  # dropped by a free rule (reason says which)
DUPLICATE = "duplicate"
WAITING = "waiting"  # its full text could not be fetched yet; tried again next run
QUEUED = "queued"  # passed the filters, waiting for Claude
LOW = "low"  # scored below the digest threshold
GATED = "gated"  # Claude found it outside the country rules
DIGEST = "digest"  # sent in the digest list
TOP = "top"  # sent as a top-match card


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


class DB:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.commit()
        self.conn.close()

    # -- jobs -------------------------------------------------------------

    def has_job(self, uid: str) -> bool:
        return self.conn.execute("SELECT 1 FROM jobs WHERE uid=?", (uid,)).fetchone() is not None

    def insert_job(
        self,
        job: Job,
        *,
        status: str,
        title_norm: str,
        company_norm: str,
        reason: str | None = None,
        now: datetime | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT OR IGNORE INTO jobs
               (uid, source, source_id, title, title_norm, company, company_norm, country, url,
                first_seen_at, status, reason, job_json)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                job.uid,
                job.source,
                job.source_id,
                job.title,
                title_norm,
                job.company,
                company_norm,
                job.country.value if job.country else None,
                job.url,
                _iso(now or utcnow()),
                status,
                reason,
                # filtered/duplicate jobs only need their id + title for dedupe, not the full text
                None if status in (FILTERED, DUPLICATE) else job.model_dump_json(),
            ),
        )

    def update_job(self, uid: str, **fields: Any) -> None:
        if not fields:
            return
        if "job" in fields:
            fields["job_json"] = fields.pop("job").model_dump_json()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE jobs SET {cols} WHERE uid=?", (*fields.values(), uid))

    def get_job(self, uid: str) -> Job | None:
        row = self.conn.execute("SELECT job_json FROM jobs WHERE uid=?", (uid,)).fetchone()
        return Job.model_validate_json(row["job_json"]) if row and row["job_json"] else None

    def job_row(self, uid: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM jobs WHERE uid=?", (uid,)).fetchone()

    def recent_company_titles(
        self, company_norm: str, country: str | None, days: int = 30
    ) -> list[sqlite3.Row]:
        since = _iso(utcnow() - timedelta(days=days))
        return self.conn.execute(
            """SELECT uid, title_norm, status FROM jobs
               WHERE company_norm=? AND IFNULL(country,'')=IFNULL(?, '') AND first_seen_at>=?""",
            (company_norm, country, since),
        ).fetchall()

    def queued_jobs(self, max_age_days: int) -> list[Job]:
        since = _iso(utcnow() - timedelta(days=max_age_days))
        rows = self.conn.execute(
            "SELECT job_json FROM jobs WHERE status=? AND first_seen_at>=? AND attempts<3",
            (QUEUED, since),
        ).fetchall()
        return [Job.model_validate_json(r["job_json"]) for r in rows if r["job_json"]]

    def sent_jobs(self, days: int = 30) -> list[Job]:
        since = _iso(utcnow() - timedelta(days=days))
        rows = self.conn.execute(
            """SELECT job_json FROM jobs WHERE status IN (?, ?) AND first_seen_at>=?
               AND job_json IS NOT NULL ORDER BY first_seen_at DESC""",
            (TOP, DIGEST, since),
        ).fetchall()
        return [Job.model_validate_json(r["job_json"]) for r in rows]

    def waiting_jobs(self, max_age_days: int) -> list[Job]:
        since = _iso(utcnow() - timedelta(days=max_age_days))
        rows = self.conn.execute(
            "SELECT job_json FROM jobs WHERE status=? AND first_seen_at>=? ORDER BY first_seen_at",
            (WAITING, since),
        ).fetchall()
        return [Job.model_validate_json(r["job_json"]) for r in rows if r["job_json"]]

    def forget_waiting(self, uid: str) -> None:
        self.conn.execute("DELETE FROM jobs WHERE uid=? AND status=?", (uid, WAITING))

    def forget_filtered(self) -> int:
        """Forget jobs dropped by the filters, so the current rules judge them if they show up again."""
        return self.conn.execute("DELETE FROM jobs WHERE status=?", (FILTERED,)).rowcount

    def bump_attempts(self, uid: str) -> None:
        self.conn.execute("UPDATE jobs SET attempts=attempts+1 WHERE uid=?", (uid,))

    # -- scores & letters ---------------------------------------------------

    def save_score(self, uid: str, model: str, score: int, assessment: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO scores VALUES (?,?,?,?,?)",
            (uid, model, score, json.dumps(assessment, ensure_ascii=False), _iso(utcnow())),
        )
        self.conn.execute("UPDATE jobs SET score=? WHERE uid=?", (score, uid))

    def get_score(self, uid: str) -> tuple[int, dict[str, Any]] | None:
        row = self.conn.execute(
            "SELECT score, assessment_json FROM scores WHERE uid=?", (uid,)
        ).fetchone()
        return (row["score"], json.loads(row["assessment_json"])) if row else None

    def save_letter(
        self, uid: str, language: str, text: str, tips: list[str], flagged: bool, model: str
    ) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO letters VALUES (?,?,?,?,?,?,?)",
            (
                uid,
                language,
                text,
                json.dumps(tips, ensure_ascii=False),
                int(flagged),
                model,
                _iso(utcnow()),
            ),
        )

    def get_letter(self, uid: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM letters WHERE uid=?", (uid,)).fetchone()

    # -- notifications & feedback ---------------------------------------------

    def record_notification(self, uid: str, kind: str, message_id: int | None) -> None:
        self.conn.execute(
            "INSERT INTO notifications (uid, kind, message_id, sent_at) VALUES (?,?,?,?)",
            (uid, kind, message_id, _iso(utcnow())),
        )

    def card_message_id(self, uid: str) -> int | None:
        row = self.conn.execute(
            "SELECT message_id FROM notifications WHERE uid=? AND kind='card' ORDER BY id DESC",
            (uid,),
        ).fetchone()
        return row["message_id"] if row else None

    def add_feedback(self, uid: str, action: str, at: datetime | None = None) -> None:
        self.conn.execute(
            "INSERT INTO feedback (uid, action, at) VALUES (?,?,?)",
            (uid, action, _iso(at or utcnow())),
        )

    def pending_letter_requests(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT DISTINCT uid FROM feedback WHERE action='letter' AND processed=0"
        ).fetchall()
        return [r["uid"] for r in rows]

    def mark_letter_requests_done(self, uids: list[str]) -> None:
        self.conn.executemany(
            "UPDATE feedback SET processed=1 WHERE action='letter' AND uid=?", [(u,) for u in uids]
        )

    def feedback_examples(self, limit: int = 12) -> list[sqlite3.Row]:
        return self.conn.execute(
            """SELECT f.action, j.title, j.company, j.country, s.assessment_json
               FROM feedback f JOIN jobs j ON j.uid=f.uid LEFT JOIN scores s ON s.uid=f.uid
               WHERE f.action IN ('like','dislike','applied')
               ORDER BY f.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()

    def applied_uids(self) -> set[str]:
        rows = self.conn.execute("SELECT uid FROM feedback WHERE action='applied'").fetchall()
        return {r["uid"] for r in rows}

    # -- runs & spend -------------------------------------------------------

    def start_run(self, dry_run: bool) -> int:
        cur = self.conn.execute(
            "INSERT INTO runs (started_at, dry_run) VALUES (?,?)", (_iso(utcnow()), int(dry_run))
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def finish_run(self, run_id: int, ok: bool, stats: dict[str, Any], cost: float) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at=?, ok=?, stats_json=?, cost_usd=? WHERE id=?",
            (
                _iso(utcnow()),
                int(ok),
                json.dumps(stats, ensure_ascii=False, default=str),
                cost,
                run_id,
            ),
        )
        self.conn.commit()

    def last_success_started_at(self) -> datetime | None:
        row = self.conn.execute(
            "SELECT started_at FROM runs WHERE ok=1 AND dry_run=0 ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return datetime.fromisoformat(row["started_at"]) if row else None

    def log_usage(
        self,
        purpose: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cache_read: int,
        cache_write: int,
        cost: float,
    ) -> None:
        self.conn.execute(
            """INSERT INTO llm_usage (at, purpose, model, input_tokens, output_tokens,
               cache_read_tokens, cache_write_tokens, cost_usd) VALUES (?,?,?,?,?,?,?,?)""",
            (
                _iso(utcnow()),
                purpose,
                model,
                input_tokens,
                output_tokens,
                cache_read,
                cache_write,
                cost,
            ),
        )

    def month_spend(self, now: datetime | None = None) -> float:
        now = now or utcnow()
        start = now.astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        row = self.conn.execute(
            "SELECT IFNULL(SUM(cost_usd),0) AS s FROM llm_usage WHERE at>=?", (_iso(start),)
        ).fetchone()
        return float(row["s"])

    # -- meta & IND ------------------------------------------------------------

    def meta_get(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def meta_set(self, key: str, value: str) -> None:
        self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def ind_replace(self, rows: list[tuple[str, str, str]]) -> None:
        self.conn.execute("DELETE FROM ind_sponsors")
        self.conn.executemany("INSERT INTO ind_sponsors VALUES (?,?,?)", rows)

    def ind_norms(self) -> list[str]:
        return [r["norm"] for r in self.conn.execute("SELECT norm FROM ind_sponsors").fetchall()]

    # -- housekeeping -------------------------------------------------------

    def prune(self, days: int) -> int:
        """Drop stored descriptions of old jobs that were never sent, to keep the DB small."""
        cutoff = _iso(utcnow() - timedelta(days=days))
        cur = self.conn.execute(
            """UPDATE jobs SET job_json=NULL
               WHERE first_seen_at<? AND status NOT IN (?, ?) AND job_json IS NOT NULL""",
            (cutoff, TOP, DIGEST),
        )
        return cur.rowcount

    def funnel(self) -> dict[str, int]:
        rows = self.conn.execute(
            "SELECT status, COUNT(*) AS n FROM jobs GROUP BY status"
        ).fetchall()
        return {r["status"]: r["n"] for r in rows}

    def commit(self) -> None:
        self.conn.commit()
