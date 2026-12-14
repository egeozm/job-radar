"""Shared async HTTP client with polite defaults and retry on 429/5xx."""

from __future__ import annotations

import asyncio
import random
from typing import Any

import httpx

BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)
DEFAULT_HEADERS = {
    "User-Agent": BROWSER_UA,
    "Accept-Language": "en-US,en;q=0.9,nl;q=0.8,tr;q=0.7",
}
RETRY_STATUSES = {429, 500, 502, 503, 504}


def make_client(timeout: float = 25.0) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        timeout=timeout,
        follow_redirects=True,
        headers=DEFAULT_HEADERS,
        limits=httpx.Limits(max_connections=24, max_keepalive_connections=12),
    )


def bot_check(resp: httpx.Response) -> bool:
    """True if the site answered with a bot check (Cloudflare challenge). Never worked around."""
    return resp.headers.get("cf-mitigated") == "challenge"


async def request(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retries: int = 2,
    backoff: float = 2.0,
    **kwargs: Any,
) -> httpx.Response:
    """Send a request, retrying transport errors and 429/5xx with exponential backoff."""
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            resp = await client.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            last_exc = exc
        else:
            if bot_check(resp):
                return resp  # the site refuses automated visits: retrying would only add load
            if resp.status_code in RETRY_STATUSES and attempt < retries:
                retry_after = resp.headers.get("retry-after", "")
                delay = float(retry_after) if retry_after.isdigit() else backoff * (2**attempt)
                await asyncio.sleep(min(delay, 30.0) + random.random())
                continue
            return resp
        await asyncio.sleep(backoff * (2**attempt))
    assert last_exc is not None
    raise last_exc


def short_error(exc: BaseException) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code}"
    msg = str(exc).strip().splitlines()[0] if str(exc).strip() else ""
    return f"{type(exc).__name__}: {msg[:160]}" if msg else type(exc).__name__
