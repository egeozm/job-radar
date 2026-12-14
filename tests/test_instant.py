"""Instant taps: the webhook writes letters right away and leaves an inbox the next run records."""
# ruff: noqa: F811  (pytest fixture imported from test_pipeline)

from __future__ import annotations

import io
import json

import respx
from rich.console import Console

from job_radar import pipeline
from job_radar.config import Secrets
from job_radar.db import DB
from job_radar.instant import Inbox, handle_update, ingest_inbox

from .test_pipeline import patched  # noqa: F401  (fixture)

API = "https://api.telegram.org/botTOKEN"
SECRETS = Secrets(anthropic_api_key="test", telegram_bot_token="TOKEN", telegram_chat_id="1001")


def _tap(update_id: int, data: str, chat: int = 1001) -> dict:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"q{update_id}",
            "data": data,
            "message": {
                "message_id": 40,
                "chat": {"id": chat},
                "reply_markup": {
                    "inline_keyboard": [[{"text": "✍️ Letter 1", "callback_data": data}]]
                },
            },
        },
    }


def _mock_telegram():
    respx.post(f"{API}/getUpdates").respond(json={"ok": True, "result": []})
    return (
        respx.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {"message_id": 77}}),
        respx.post(f"{API}/sendDocument").respond(json={"ok": True, "result": {"message_id": 78}}),
        respx.post(f"{API}/answerCallbackQuery").respond(json={"ok": True, "result": True}),
        respx.post(f"{API}/editMessageReplyMarkup").respond(json={"ok": True, "result": True}),
    )


async def _hunt_once(tmp_path, settings, profile) -> tuple[DB, str]:
    state = tmp_path / "state"
    state.mkdir()
    db = DB(state / "jobs.db")
    await pipeline.run(
        tmp_path, settings, profile, SECRETS, [], db, console=Console(file=io.StringIO())
    )
    uid = db.conn.execute("SELECT uid FROM jobs WHERE status='digest' LIMIT 1").fetchone()["uid"]
    return db, uid


@respx.mock
async def test_letter_tap_sends_letter_now_and_next_run_records_it(
    patched, settings, profile, tmp_path
):  # noqa: F811
    send, doc, answer, _ = _mock_telegram()
    db, uid = await _hunt_once(tmp_path, settings, profile)
    db.commit()
    before_msgs, before_docs = send.call_count, doc.call_count
    inbox = Inbox(tmp_path / "state" / "inbox")
    kwargs = dict(
        settings=settings,
        profile=profile,
        secrets=SECRETS,
        state_dir=tmp_path / "state",
        inbox=inbox,
    )

    result = await handle_update(_tap(500, f"w:{uid}"), **kwargs)

    assert "letter" in result and "sent" in result
    assert "Writing your cover letter" in json.loads(answer.calls[0].request.content)["text"]
    texts = [json.loads(c.request.content)["text"] for c in send.calls[before_msgs:]]
    assert len(texts) == 2 and texts[1].startswith("Dear Hiring Team")  # card, then the letter
    assert doc.call_count == before_docs + 1  # the PDF
    ((path, rec),) = inbox.items()
    assert rec["state"] == "done" and rec["letter_status"] == "sent" and rec["letter"]["text"]
    assert db.get_letter(uid) is None  # the webhook never writes jobs.db itself

    # Telegram re-delivers the same tap: nothing is sent twice
    assert "duplicate" in await handle_update(_tap(500, f"w:{uid}"), **kwargs)
    assert send.call_count == before_msgs + 2

    # The next scheduled run records it and doesn't write the letter again
    count, done = ingest_inbox(inbox, db)
    assert count == 1 and done == [path]
    assert db.get_letter(uid)["text"].startswith("Dear Hiring Team")
    assert db.pending_letter_requests() == []
    assert db.job_row(uid)["status"] == "top"
    db.close()


@respx.mock
async def test_other_taps_are_acknowledged_and_saved(patched, settings, profile, tmp_path):  # noqa: F811
    send, _, answer, edit = _mock_telegram()
    db, uid = await _hunt_once(tmp_path, settings, profile)
    inbox = Inbox(tmp_path / "state" / "inbox")
    kwargs = dict(
        settings=settings,
        profile=profile,
        secrets=SECRETS,
        state_dir=tmp_path / "state",
        inbox=inbox,
    )
    sent_before = send.call_count

    await handle_update(_tap(600, f"l:{uid}"), **kwargs)
    await handle_update(_tap(601, f"l:{uid}", chat=999), **kwargs)  # someone else's chat

    assert send.call_count == sent_before  # no messages, just the toast and the ✔ on the button
    assert "Noted" in json.loads(answer.calls[0].request.content)["text"]
    assert edit.call_count == 1
    assert [r["action"] for _, r in inbox.items()] == ["like"]
    db.close()


@respx.mock
async def test_run_reads_inbox_instead_of_get_updates(patched, settings, profile, db, tmp_path):  # noqa: F811
    _mock_telegram()
    get_updates = respx.routes[0]
    inbox_dir = tmp_path / "inbox"
    Inbox(inbox_dir).write(
        700,
        {
            "update_id": 700,
            "uid": "x1",
            "action": "dislike",
            "at": "2026-11-14T07:00:00+00:00",
            "state": "done",
        },
    )
    stats = await pipeline.run(
        tmp_path,
        settings,
        profile,
        SECRETS,
        [],
        db,
        console=Console(file=io.StringIO()),
        inbox_dir=inbox_dir,
    )
    assert get_updates.call_count == 0
    assert stats.feedback == 1 and stats.inbox_files == [inbox_dir / "700.json"]
    assert [r["action"] for r in db.conn.execute("SELECT action FROM feedback")] == ["dislike"]


@respx.mock
async def test_old_letter_button_when_letters_are_off(patched, settings, profile, tmp_path):  # noqa: F811
    send, _, answer, _ = _mock_telegram()
    settings.letters_enabled = False
    inbox = Inbox(tmp_path / "state" / "inbox")
    await handle_update(
        _tap(800, "w:abc123"),
        settings=settings,
        profile=profile,
        secrets=SECRETS,
        state_dir=tmp_path / "state",
        inbox=inbox,
    )
    assert "switched off" in json.loads(answer.calls[0].request.content)["text"]
    assert send.call_count == 0 and inbox.items() == []
