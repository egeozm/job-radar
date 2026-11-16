from __future__ import annotations

import json

import httpx
import respx

from job_radar.filters import Candidate
from job_radar.models import Country
from job_radar.notify.messages import Match, card_html, card_keyboard, digest_keyboard
from job_radar.notify.telegram import Telegram, ingest_feedback
from job_radar.render import find_fonts, letter_filename, render_letter_pdf

from .conftest import NOW, make_assessment, make_job

API = "https://api.telegram.org/botTOKEN"


def _match(**kw) -> Match:
    cand = Candidate.of(make_job())
    cand.job.country = Country.NL
    cand.ind_sponsor = True
    return Match(cand, make_assessment(), 88, **kw)


def test_card_has_quick_apply_to_company_form():
    m = _match(letter_text="Dear Hiring Team,", letter_tips=["Lead with the PyTorch project"])
    text = card_html(m, NOW)
    assert "🔥 <b>88</b>/100" in text and "🛂 IND sponsor" in text and "CV tips" in text
    rows = card_keyboard(m)
    assert (
        rows[0][0]["text"].startswith("⚡ Quick apply")
        and rows[0][0]["url"] == m.cand.job.apply_links[0].url
    )
    datas = [b["callback_data"] for b in rows[1]]
    assert datas == [f"a:{m.uid}", f"l:{m.uid}", f"d:{m.uid}"]
    # without a letter, a ✍️ Letter button is offered
    no_letter = card_keyboard(_match())
    assert any(b.get("callback_data", "").startswith("w:") for b in no_letter[1])
    assert digest_keyboard([m])[0][0]["text"] == "⚡ Apply 1"


@respx.mock
async def test_send_message_payload():
    route = respx.post(f"{API}/sendMessage").respond(
        json={"ok": True, "result": {"message_id": 42}}
    )
    async with httpx.AsyncClient() as http:
        tg = Telegram(http, "TOKEN", "1001")
        mid = await tg.send_message(
            "<b>hi</b>", buttons=[[{"text": "⚡", "url": "https://x"}]], reply_to=7
        )
    body = json.loads(route.calls[0].request.content)
    assert mid == 42 and body["parse_mode"] == "HTML" and body["chat_id"] == "1001"
    assert body["reply_markup"]["inline_keyboard"][0][0]["url"] == "https://x"
    assert body["reply_parameters"]["message_id"] == 7


@respx.mock
async def test_ingest_feedback_records_only_own_chat(db):
    keyboard = [
        [{"text": "⚡ Quick apply", "url": "https://x"}],
        [
            {"text": "✅ Applied", "callback_data": "a:abc123"},
            {"text": "👍", "callback_data": "l:abc123"},
        ],
    ]
    db.meta_set("telegram_offset", "51866881")  # left by older versions; must not hide taps
    updates = respx.post(f"{API}/getUpdates").respond(
        json={
            "ok": True,
            "result": [
                {
                    "update_id": 10,  # lower than the old offset: Telegram restarted numbering
                    "callback_query": {
                        "id": "q1",
                        "data": "a:abc123",
                        "message": {
                            "message_id": 5,
                            "chat": {"id": 1001},
                            "reply_markup": {"inline_keyboard": keyboard},
                        },
                    },
                },
                {
                    "update_id": 11,
                    "callback_query": {
                        "id": "q2",
                        "data": "l:abc123",
                        "message": {"message_id": 6, "chat": {"id": 999}},
                    },
                },  # someone else: ignored
            ],
        }
    )
    edit = respx.post(f"{API}/editMessageReplyMarkup").respond(json={"ok": True, "result": True})
    async with httpx.AsyncClient() as http:
        n = await ingest_feedback(Telegram(http, "TOKEN", "1001"), db)
    assert n == 1
    assert [r["action"] for r in db.conn.execute("SELECT action FROM feedback")] == ["applied"]
    sent = [json.loads(c.request.content) for c in updates.calls]
    assert "offset" not in sent[0] and sent[1]["offset"] == 12  # read all, then confirm
    new_kb = json.loads(edit.calls[0].request.content)["reply_markup"]["inline_keyboard"]
    assert new_kb[1][0]["text"] == "✔ ✅ Applied" and new_kb[0][0]["url"] == "https://x"


def test_pdf_render_with_turkish_letters(tmp_path, profile):
    job = make_job(title="Junior Yazılım Mühendisi", company="Şirket A.Ş.")
    text = "Sayın İşe Alım Ekibi,\n\nÇalışmalarınızı ilgiyle takip ediyorum: ğüşöçı.\n\nSaygılarımla,\nTest Candidate"
    path = render_letter_pdf(text, profile, job, tmp_path, language="tr", now=NOW)
    assert path.name == letter_filename(job) == "CoverLetter_SirketAS_JuniorYazilimMuhendisi.pdf"
    assert path.stat().st_size > 1000
    assert find_fonts() is not None  # macOS Arial or Linux DejaVu
