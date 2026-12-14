"""End to end: fake sources + fake Claude through filters, gate, letters, PDFs and notifications."""

from __future__ import annotations

import io
import json

import pytest
import respx
from rich.console import Console

from job_radar import pipeline
from job_radar.config import Secrets
from job_radar.llm.schemas import Claim, CoverLetter, SubScores
from job_radar.llm.scorer import Scorer
from job_radar.llm.writer import LetterResult, LetterWriter
from job_radar.models import ApplyLink, LinkKind
from job_radar.sources.base import Source

from .conftest import (
    DUTCH_DESC,
    ENGLISH_DESC,
    NOW,
    TURKISH_DESC,
    TURKISH_DESC_ISTANBUL,
    make_assessment,
    make_job,
)


class FakeSource(Source):
    name = "fake"

    def __init__(self, jobs):
        super().__init__()
        self._jobs = jobs

    def check(self, ctx):
        return None

    async def fetch(self, ctx):
        return list(self._jobs)


def sample_jobs():
    li_url = "https://www.linkedin.com/jobs/view/900000001/"
    return [
        make_job(source_id="a:1", title="Junior ML Engineer", company="Acme"),  # top
        make_job(
            source="linkedin",
            source_id="900000001",
            title="Junior ML Engineer",
            company="Acme B.V.",
            url=li_url,
            apply_links=[ApplyLink(url=li_url, kind=LinkKind.LINKEDIN)],
        ),  # dup
        make_job(
            source_id="a:2",
            title="Data Scientist",
            company="Beta",
            location="Utrecht",
            description=DUTCH_DESC,
        ),  # Dutch posting -> dropped
        make_job(
            source_id="a:3", title="Senior Data Scientist", company="Gamma"
        ),  # senior -> dropped
        make_job(
            source_id="a:4",
            title="Data Science Intern",
            company="Delta",
            location="İstanbul, Türkiye",
        ),  # TR internship -> dropped
        make_job(
            source_id="a:5",
            title="Yazılım Mühendisi",
            company="Epsilon",
            location="İzmir, Türkiye",
            description=TURKISH_DESC,
        ),  # digest
        make_job(
            source_id="a:6", title="Data Analyst", company="Zeta", location="Rotterdam"
        ),  # gated
        make_job(
            source_id="a:7", title="Junior Data Analyst", company="Eta"
        ),  # NL junior job -> scored, gated by the fake
        make_job(
            source_id="a:8",
            title="Junior Software Engineer",
            company="Theta",
            location="İstanbul, Türkiye",
            description=TURKISH_DESC_ISTANBUL,
        ),  # TR on-site outside İzmir -> dropped
    ]


async def fake_assess(self, cand, now):
    title = cand.job.title
    if title.startswith("Junior ML Engineer"):
        return make_assessment()
    if title.startswith("Yazılım"):
        return make_assessment(
            level="junior",
            office_city="İzmir",
            posting_language="tr",
            subscores=SubScores(skills=60, level=60, role=60, logistics=60),
        )
    return make_assessment(level="medior")


async def fake_write(self, cand, a, now):
    letter = CoverLetter(
        language="en",
        greeting=f"Dear Hiring Team at {cand.job.company},",
        paragraphs=["I built things."],
        closing="Kind regards,",
        claims=[Claim(claim="x", cv_quote="automated SQL reporting pipelines")],
        cv_tips=["Lead with the PyTorch project"],
    )
    return LetterResult(
        letter,
        f"Dear Hiring Team at {cand.job.company},\n\nI built things.\n\nKind regards,\nTest Candidate",
        "en",
        [],
    )


@pytest.fixture
def patched(monkeypatch, settings):
    settings.letters_enabled = (
        True  # switched off in config/settings.yaml; the feature is still tested
    )
    monkeypatch.setattr(pipeline, "build_sources", lambda: [FakeSource(sample_jobs())])
    monkeypatch.setattr(pipeline, "utcnow", lambda: NOW)  # sample jobs are dated relative to NOW

    async def no_ind(*args, **kwargs):
        return "skipped in tests"

    async def no_fetch(*args, **kwargs):
        return 0

    monkeypatch.setattr(pipeline, "sync_ind_register", no_ind)
    monkeypatch.setattr(pipeline, "fetch_full_texts", no_fetch)
    monkeypatch.setattr(Scorer, "assess", fake_assess)
    monkeypatch.setattr(LetterWriter, "write", fake_write)


def _statuses(db):
    return {
        r["title"] + "@" + r["company"]: r["status"]
        for r in db.conn.execute("SELECT title, company, status FROM jobs")
    }


async def test_dry_run_end_to_end(patched, settings, profile, db, tmp_path):
    out = io.StringIO()
    stats = await pipeline.run(
        tmp_path,
        settings,
        profile,
        Secrets(anthropic_api_key="test"),
        [],
        db,
        dry_run=True,
        console=Console(file=out, width=140),
    )
    assert (stats.top, stats.digest, stats.gated, stats.duplicates, stats.filtered) == (
        1,
        1,
        2,
        1,
        4,
    )
    st = _statuses(db)
    assert st["Junior ML Engineer@Acme"] == "top"
    assert st["Junior ML Engineer@Acme B.V."] == "duplicate"
    assert st["Yazılım Mühendisi@Epsilon"] == "digest"
    assert st["Data Analyst@Zeta"] == st["Junior Data Analyst@Eta"] == "gated"
    assert (
        st["Data Scientist@Beta"]
        == st["Senior Data Scientist@Gamma"]
        == st["Data Science Intern@Delta"]
        == st["Junior Software Engineer@Theta"]
        == "filtered"
    )
    text = out.getvalue()
    assert "⚡ Quick apply → https://job-boards.greenhouse.io/acme/jobs/1" in text
    assert "Dear Hiring Team at Acme" in text
    assert list(tmp_path.glob("out/*/CoverLetter_Acme_JuniorMlEngineer.pdf"))


@respx.mock
async def test_telegram_run_sends_card_letter_pdf_digest_summary(
    patched, settings, profile, db, tmp_path
):
    api = "https://api.telegram.org/botTOKEN"
    respx.post(f"{api}/getUpdates").respond(json={"ok": True, "result": []})
    send = respx.post(f"{api}/sendMessage").respond(json={"ok": True, "result": {"message_id": 1}})
    doc = respx.post(f"{api}/sendDocument").respond(json={"ok": True, "result": {"message_id": 2}})
    secrets = Secrets(anthropic_api_key="test", telegram_bot_token="TOKEN", telegram_chat_id="1001")

    await pipeline.run(
        tmp_path, settings, profile, secrets, [], db, console=Console(file=io.StringIO())
    )
    texts = [json.loads(c.request.content)["text"] for c in send.calls]
    assert len(texts) == 5  # digest (Turkey), then the Netherlands header, card, letter; summary
    # 0.40*85 + 0.25*90 + 0.20*90 + 0.15*80 = 86.5, +3 freshness = 89.5 -> 90
    assert texts[2].startswith("🇳🇱 🔥 <b>90</b>/100")
    card_markup = json.loads(send.calls[2].request.content)["reply_markup"]["inline_keyboard"]
    assert card_markup[0][0]["url"] == "https://job-boards.greenhouse.io/acme/jobs/1"
    assert texts[3].startswith("Dear Hiring Team at Acme")
    assert "Good matches" in texts[0] and "Job Radar" in texts[4]
    assert doc.call_count == 1

    # a second run finds nothing new and sends only the summary
    await pipeline.run(
        tmp_path, settings, profile, secrets, [], db, console=Console(file=io.StringIO())
    )
    assert send.call_count == 6 and doc.call_count == 1


@respx.mock
async def test_results_grouped_by_country_without_letters(
    patched, settings, profile, db, tmp_path, monkeypatch
):
    settings.letters_enabled = False
    jobs = [
        make_job(source_id="b:1", title="Junior ML Engineer", company="Danco", location="Aarhus"),
        *sample_jobs(),
    ]
    monkeypatch.setattr(pipeline, "build_sources", lambda: [FakeSource(jobs)])
    api = "https://api.telegram.org/botTOKEN"
    respx.post(f"{api}/getUpdates").respond(json={"ok": True, "result": []})
    send = respx.post(f"{api}/sendMessage").respond(json={"ok": True, "result": {"message_id": 1}})
    secrets = Secrets(anthropic_api_key="test", telegram_bot_token="TOKEN", telegram_chat_id="1001")

    stats = await pipeline.run(
        tmp_path, settings, profile, secrets, [], db, console=Console(file=io.StringIO())
    )
    bodies = [json.loads(c.request.content) for c in send.calls]
    texts = [b["text"] for b in bodies]
    assert stats.letters == 0 and len(texts) == 6  # digest, 2 × (country header + card), summary
    assert texts[0].startswith("📋 🇹🇷 <b>Turkey</b> · <b>Good matches</b> (1)")
    assert texts[1] == "🇳🇱 <b>NETHERLANDS</b> · 1 top match" and "Acme" in texts[2]
    assert texts[3] == "🇩🇰 <b>DENMARK</b> · 1 top match" and "Danco" in texts[4]
    assert "🇩🇰 Denmark: 1 top · 0 good" in texts[5] and "letters" not in texts[5]
    assert "✍️" not in json.dumps(bodies, ensure_ascii=False)  # no letter buttons or hints


async def test_linkedin_job_without_text_waits_then_gets_judged(
    patched, settings, profile, db, tmp_path, monkeypatch
):
    def linkedin_job(i):
        return make_job(
            source="linkedin",
            source_id=str(i),
            company=f"Co{i}",
            title="Junior ML Engineer",
            description="",
        )

    class LinkedIn(FakeSource):
        detail_sources = frozenset({"linkedin"})
        texts: dict = {}

        async def fetch_details(self, ctx, jobs):
            for job in jobs:
                job.description = self.texts.get(job.source_id, "")

    async def hunt(jobs):
        monkeypatch.setattr(pipeline, "build_sources", lambda: [LinkedIn(jobs)])
        return await pipeline.run(
            tmp_path,
            settings,
            profile,
            Secrets(anthropic_api_key="test"),
            [],
            db,
            dry_run=True,
            letters=False,
            console=Console(file=io.StringIO()),
        )

    monkeypatch.setattr("job_radar.db.utcnow", lambda: NOW)
    first = await hunt([linkedin_job(1), linkedin_job(2), linkedin_job(3)])
    assert (first.waiting, first.scored) == (3, 0)
    LinkedIn.texts = {"1": ENGLISH_DESC, "2": DUTCH_DESC}
    second = await hunt([linkedin_job(1)])  # still listed: must not be handled twice
    assert (second.new, second.waiting, second.top) == (0, 1, 1)
    assert second.drop_reasons and _statuses(db)["Junior ML Engineer@Co2"] == "filtered"
    await hunt([])
    await hunt([])
    assert _statuses(db)["Junior ML Engineer@Co3"] == "filtered"  # gave up after 4 runs


async def test_repeats_are_merged_within_and_across_runs(
    patched, settings, profile, db, tmp_path, monkeypatch
):
    async def same(self, a, b, now):
        return True

    monkeypatch.setattr("job_radar.llm.merger.Merger.same", same)
    monkeypatch.setattr("job_radar.db.utcnow", lambda: NOW)

    async def hunt(*jobs):
        monkeypatch.setattr(pipeline, "build_sources", lambda: [FakeSource(list(jobs))])
        return await pipeline.run(
            tmp_path,
            settings,
            profile,
            Secrets(anthropic_api_key="test"),
            [],
            db,
            dry_run=True,
            letters=False,
            console=Console(file=io.StringIO()),
        )

    first = await hunt(
        make_job(source_id="r:1", title="Junior ML Engineer", company="Rho"),
        make_job(source_id="r:2", title="Junior ML Engineer - Build Real Features", company="Rho"),
    )
    assert (first.scored, first.top, first.merged) == (2, 1, 1)
    later = await hunt(
        make_job(
            source_id="r:3", title="Junior ML Engineer, Production Voice Agents", company="Rho"
        )
    )
    assert (later.top, later.merged) == (0, 1)
    assert sorted(_statuses(db).values()) == ["duplicate", "duplicate", "top"]
