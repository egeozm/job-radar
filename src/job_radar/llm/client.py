"""Thin wrapper around the Anthropic SDK: structured outputs, refusal fallbacks, cost + budget tracking."""

from __future__ import annotations

import asyncio
from typing import Any, TypeVar

import anthropic
from anthropic import AsyncAnthropic
from pydantic import BaseModel

from ..config import LLMSettings
from ..db import DB

T = TypeVar("T", bound=BaseModel)

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class LLMError(Exception):
    pass


class LLMRefusal(LLMError):
    pass


class BudgetExceeded(LLMError):
    pass


class AccountProblem(LLMError):
    """Credit ran out, or the API key was rejected: every later call would fail too."""


def account_problem(exc: Exception) -> AccountProblem | None:
    text = str(exc).lower()
    if isinstance(exc, anthropic.BadRequestError) and ("credit" in text or "billing" in text):
        return AccountProblem(
            "Your Anthropic credit has run out. Top up at console.anthropic.com → Billing; "
            "jobs stay queued and are scored on the next run."
        )
    if isinstance(exc, anthropic.AuthenticationError):
        return AccountProblem(
            "The Anthropic API key was rejected (revoked or wrong). Update ANTHROPIC_API_KEY."
        )
    if isinstance(exc, anthropic.PermissionDeniedError):
        return AccountProblem(f"The Anthropic API key lacks permission: {str(exc)[:160]}")
    return None


class Claude:
    def __init__(self, settings: LLMSettings, db: DB | None = None, api_key: str | None = None):
        self.settings = settings
        self.db = db
        self.client = (
            AsyncAnthropic(api_key=api_key, max_retries=4)
            if api_key
            else AsyncAnthropic(max_retries=4)
        )
        self.sem = asyncio.Semaphore(settings.concurrency)
        self.run_cost = 0.0
        self.calls = 0
        self.fatal: AccountProblem | None = None

    # -- money --------------------------------------------------------------

    def cost_of(self, model: str, usage: Any) -> float:
        price = self.settings.prices.get(model) or self.settings.prices.get(
            self.settings.score_model
        )
        if price is None:
            return 0.0
        return (
            (getattr(usage, "input_tokens", 0) or 0) * price.input
            + (getattr(usage, "output_tokens", 0) or 0) * price.output
            + (getattr(usage, "cache_read_input_tokens", 0) or 0) * price.cache_read
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0) * price.cache_write
        ) / 1_000_000

    def month_spend(self) -> float:
        return self.db.month_spend() if self.db else self.run_cost

    def can_spend(self, purpose: str) -> bool:
        limit = self.settings.monthly_budget_usd
        if purpose == "letter":
            limit *= self.settings.letters_stop_at
        return self.month_spend() < limit

    # -- calls --------------------------------------------------------------

    async def parse(
        self,
        *,
        purpose: str,
        model: str,
        effort: str,
        system: list[dict[str, Any]],
        user: str,
        schema: type[T],
        max_tokens: int = 8000,
    ) -> T:
        if self.fatal:
            raise self.fatal  # don't keep calling once credit is gone or the key is rejected
        if not self.can_spend(purpose):
            raise BudgetExceeded(f"monthly budget reached for {purpose}")
        kwargs: dict[str, Any] = {
            "model": model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
            "output_format": schema,
            "output_config": {"effort": effort},
        }
        async with self.sem:
            if self.fatal:
                raise self.fatal
            try:
                # Server-side refusal fallbacks exist for Opus/Sonnet/Fable models, not Haiku.
                if self.settings.refusal_fallbacks and not model.startswith("claude-haiku"):
                    resp = await self.client.beta.messages.parse(
                        **kwargs, betas=[FALLBACK_BETA], fallbacks="default"
                    )
                else:
                    resp = await self.client.messages.parse(**kwargs)
            except anthropic.APIStatusError as exc:
                problem = account_problem(exc)
                if problem:
                    self.fatal = problem
                    raise problem from exc
                raise
        served_by = getattr(resp, "model", None) or model
        cost = self.cost_of(served_by, resp.usage)
        self.run_cost += cost
        self.calls += 1
        if self.db:
            u = resp.usage
            self.db.log_usage(
                purpose,
                served_by,
                getattr(u, "input_tokens", 0) or 0,
                getattr(u, "output_tokens", 0) or 0,
                getattr(u, "cache_read_input_tokens", 0) or 0,
                getattr(u, "cache_creation_input_tokens", 0) or 0,
                cost,
            )
            self.db.commit()
        if resp.stop_reason == "refusal":
            raise LLMRefusal("Claude declined this request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("response was cut off (max_tokens)")
        parsed = resp.parsed_output
        if parsed is None:
            raise LLMError("no structured output in response")
        return parsed
