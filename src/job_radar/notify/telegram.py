"""Telegram Bot API over httpx: cards, letters, PDFs, digest, summary, and reading button taps."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from ..db import DB
from .messages import ACTIONS

API = "https://api.telegram.org/bot{token}/{method}"


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, http: httpx.AsyncClient, token: str, chat_id: str | None):
        self.http = http
        self.token = token
        self.chat_id = str(chat_id) if chat_id else None

    async def call(self, method: str, files: dict | None = None, **params: Any) -> Any:
        url = API.format(token=self.token, method=method)
        for attempt in range(3):
            if files:
                data = {
                    k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v))
                    for k, v in params.items()
                }
                resp = await self.http.post(url, data=data, files=files, timeout=60)
            else:
                resp = await self.http.post(url, json=params, timeout=30)
            try:
                body = resp.json()
            except ValueError as exc:
                raise TelegramError(f"{method}: HTTP {resp.status_code}") from exc
            if body.get("ok"):
                return body.get("result")
            retry_after = (body.get("parameters") or {}).get("retry_after")
            if resp.status_code == 429 and retry_after and attempt < 2:
                await asyncio.sleep(float(retry_after) + 0.5)
                continue
            raise TelegramError(f"{method}: {body.get('description', resp.status_code)}")
        raise TelegramError(f"{method}: rate limited")

    async def send_message(
        self,
        text: str,
        *,
        buttons: list[list[dict]] | None = None,
        html: bool = True,
        reply_to: int | None = None,
    ) -> int:
        params: dict[str, Any] = {
            "chat_id": self.chat_id,
            "text": text[:4096],
            "link_preview_options": {"is_disabled": True},
        }
        if html:
            params["parse_mode"] = "HTML"
        if buttons:
            params["reply_markup"] = {"inline_keyboard": buttons}
        if reply_to:
            params["reply_parameters"] = {
                "message_id": reply_to,
                "allow_sending_without_reply": True,
            }
        result = await self.call("sendMessage", **params)
        await asyncio.sleep(0.35)  # stay well under Telegram's per-chat rate limit
        return int(result["message_id"])

    async def send_document(
        self, path: Path, caption: str = "", reply_to: int | None = None
    ) -> int:
        params: dict[str, Any] = {"chat_id": self.chat_id, "caption": caption[:1024]}
        if reply_to:
            params["reply_parameters"] = {
                "message_id": reply_to,
                "allow_sending_without_reply": True,
            }
        with open(path, "rb") as fh:
            files = {"document": (path.name, fh.read(), "application/pdf")}
        result = await self.call("sendDocument", files=files, **params)
        await asyncio.sleep(0.35)
        return int(result["message_id"])

    async def edit_buttons(self, message_id: int, buttons: list[list[dict]]) -> None:
        await self.call(
            "editMessageReplyMarkup",
            chat_id=self.chat_id,
            message_id=message_id,
            reply_markup={"inline_keyboard": buttons},
        )

    async def get_updates(self, offset: int | None = None) -> list[dict]:
        params: dict[str, Any] = {"timeout": 0, "allowed_updates": ["callback_query", "message"]}
        if offset is not None:
            params["offset"] = offset
        return await self.call("getUpdates", **params) or []

    async def get_me(self) -> dict:
        return await self.call("getMe")


def _mark_pressed(keyboard: list[list[dict]], data: str) -> list[list[dict]]:
    """Return the keyboard with the tapped button marked ✔ (and made inert)."""
    rows = []
    for row in keyboard:
        new_row = []
        for btn in row:
            if btn.get("callback_data") == data:
                new_row.append({"text": f"✔ {btn['text']}", "callback_data": "noop"})
            else:
                new_row.append(btn)
        rows.append(new_row)
    return rows


async def ingest_feedback(tg: Telegram, db: DB) -> int:
    """Record button taps made since the last run and mark them on the messages. Returns the count."""
    last = int(db.meta_get("telegram_offset", "0") or 0)
    updates = await tg.get_updates(last + 1 if last else None)
    recorded = 0
    for update in updates:
        last = max(last, int(update["update_id"]))
        cq = update.get("callback_query")
        if not cq:
            continue
        message = cq.get("message") or {}
        if str((message.get("chat") or {}).get("id")) != tg.chat_id:
            continue  # only your own chat counts
        data = cq.get("data") or ""
        code, _, uid = data.partition(":")
        if code not in ACTIONS or not uid:
            continue
        db.add_feedback(uid, ACTIONS[code])
        recorded += 1
        keyboard = (message.get("reply_markup") or {}).get("inline_keyboard")
        if keyboard:
            try:
                await tg.edit_buttons(message["message_id"], _mark_pressed(keyboard, data))
            except TelegramError:
                pass  # message too old to edit, or unchanged
    db.meta_set("telegram_offset", str(last))
    db.commit()
    return recorded
