"""Problems you need to act on (credit, key, budget, crashes) must reach Telegram."""

from __future__ import annotations

import io
import json

import anthropic
import httpx
import pytest
import respx
from rich.console import Console

from job_radar import pipeline
from job_radar.config import Secrets
from job_radar.llm.client import AccountProblem, BudgetExceeded, Claude, account_problem
from job_radar.llm.scorer import Scorer

from .test_pipeline import patched  # noqa: F401  (fixture)

API = "https://api.telegram.org/botTOKEN"
SECRETS = Secrets(anthropic_api_key="test", telegram_bot_token="TOKEN", telegram_chat_id="1001")


def _api_error(cls, status: int, message: str):
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    return cls(message, response=httpx.Response(status, request=req), body=None)


def test_account_problem_detection():
    credit = _api_error(
        anthropic.BadRequestError,
        400,
        "Your credit balance is too low to access the Anthropic API.",
    )
    assert "credit has run out" in str(account_problem(credit))
    assert "rejected" in str(
        account_problem(_api_error(anthropic.AuthenticationError, 401, "invalid x-api-key"))
    )
    assert (
        account_problem(_api_error(anthropic.BadRequestError, 400, "max_tokens too large")) is None
    )


async def test_client_stops_calling_after_credit_runs_out(settings, monkeypatch):
    claude = Claude(settings.llm, None, "test")
    calls = 0

    async def boom(**kwargs):
        nonlocal calls
        calls += 1
        raise _api_error(anthropic.BadRequestError, 400, "Your credit balance is too low.")

    monkeypatch.setattr(claude.client.messages, "parse", boom)
    for _ in range(3):
        with pytest.raises(AccountProblem):
            await claude.parse(
                purpose="score",
                model="claude-haiku-5-5",
                effort="low",
                system=[],
                user="x",
                schema=object,
            )
    assert calls == 1


def _summary(send) -> str:
    return json.loads(send.calls[-1].request.content)["text"]


@respx.mock
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AccountProblem("Your Anthropic credit has run out. Top up."), "credit has run out"),
        (BudgetExceeded("budget"), "Monthly Claude budget"),
    ],
)
async def test_summary_leads_with_alert(
    patched, monkeypatch, settings, profile, db, tmp_path, error, expected
):  # noqa: F811
    async def fail(self, cand, now):
        raise error

    monkeypatch.setattr(Scorer, "assess", fail)
    respx.post(f"{API}/getUpdates").respond(json={"ok": True, "result": []})
    send = respx.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {"message_id": 1}})
    stats = await pipeline.run(
        tmp_path, settings, profile, SECRETS, [], db, console=Console(file=io.StringIO())
    )
    assert stats.alerts and expected in stats.alerts[0]
    assert _summary(send).startswith("❗ <b>") and expected in _summary(send)


@respx.mock
async def test_crash_sends_telegram_alert(patched, monkeypatch, settings, profile, db, tmp_path):  # noqa: F811
    async def crash(*args, **kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(pipeline, "_filter_new", crash)
    respx.post(f"{API}/getUpdates").respond(json={"ok": True, "result": []})
    send = respx.post(f"{API}/sendMessage").respond(json={"ok": True, "result": {"message_id": 1}})
    with pytest.raises(RuntimeError):
        await pipeline.run(
            tmp_path, settings, profile, SECRETS, [], db, console=Console(file=io.StringIO())
        )
    assert "Job Radar run failed" in _summary(send) and "disk full" in _summary(send)
