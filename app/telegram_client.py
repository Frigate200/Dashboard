import asyncio
import logging
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger(__name__)


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    """Async Telegram Bot API client with retry/backoff for 429 and transient errors."""

    def __init__(self, bot_token: str, proxy: Optional[str] = None, timeout: float = 15.0) -> None:
        self.bot_token = (bot_token or "").strip()
        self.proxy = (proxy or "").strip() or None
        self.timeout = timeout
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}" if self.bot_token else ""

    def _client(self) -> httpx.AsyncClient:
        kwargs: Dict[str, Any] = {"timeout": self.timeout}
        if self.proxy:
            kwargs["proxy"] = self.proxy
        return httpx.AsyncClient(**kwargs)

    async def get_me(self) -> Dict[str, Any]:
        if not self.bot_token:
            raise TelegramError("Не задан Telegram Bot Token")
        data = await self._request("GET", "/getMe")
        return data.get("result") or {}

    async def get_updates_raw(self, offset: Optional[int] = None, timeout: int = 10, limit: int = 20) -> List[Dict[str, Any]]:
        if not self.bot_token:
            return []
        params: Dict[str, Any] = {"limit": limit, "timeout": timeout}
        if offset is not None:
            params["offset"] = offset
        data = await self._request("GET", "/getUpdates", params=params)
        return data.get("result") or []

    async def get_recent_chats(self, limit: int = 20) -> List[Dict[str, Any]]:
        if not self.bot_token:
            raise TelegramError("Не задан Telegram Bot Token")
        data = await self._request("GET", "/getUpdates", params={"limit": limit})
        chats_map: Dict[str, Dict[str, Any]] = {}
        for upd in data.get("result") or []:
            msg = upd.get("message") or upd.get("channel_post") or upd.get("edited_message") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is None:
                continue
            cid_str = str(cid)
            title = chat.get("title") or " ".join(
                p for p in [chat.get("first_name"), chat.get("last_name")] if p
            ) or chat.get("username") or cid_str
            entry: Dict[str, Any] = {
                "chat_id": cid_str,
                "type": chat.get("type", ""),
                "title": title,
                "username": chat.get("username", ""),
            }
            if msg.get("message_thread_id") is not None:
                entry["thread_id"] = str(msg["message_thread_id"])
            chats_map[cid_str] = entry
        return list(chats_map.values())

    async def send_message(
        self,
        chat_id: str,
        text: str,
        *,
        thread_id: Optional[str] = None,
        parse_mode: str = "HTML",
        disable_web_page_preview: bool = True,
        reply_markup: Optional[Dict[str, Any]] = None,
        max_retries: int = 3,
    ) -> Tuple[bool, str, int]:
        """Send message with exponential backoff retry. Returns (ok, error_message, attempts)."""
        if not self.bot_token:
            return False, "Не задан Telegram Bot Token", 0
        if not chat_id:
            return False, "Не задан Telegram Chat ID", 0

        payload: Dict[str, Any] = {
            "chat_id": str(chat_id).strip(),
            "text": text,
            "parse_mode": parse_mode,
            "disable_web_page_preview": disable_web_page_preview,
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup
        if thread_id and str(thread_id).strip():
            try:
                payload["message_thread_id"] = int(str(thread_id).strip())
            except ValueError:
                return False, f"Некорректный THREAD_ID: {thread_id}", 1

        last_err = ""
        for attempt in range(1, max_retries + 1):
            try:
                async with self._client() as client:
                    resp = await client.post(f"{self.base_url}/sendMessage", json=payload)

                if resp.status_code == 200:
                    body = resp.json()
                    if body.get("ok"):
                        return True, "", attempt
                    last_err = str(body.get("description") or "Telegram API returned ok=false")
                    return False, last_err, attempt

                if resp.status_code == 429:
                    retry_after = 2
                    try:
                        retry_after = int(resp.json().get("parameters", {}).get("retry_after", 2))
                    except Exception:
                        pass
                    last_err = f"Rate limit (429), retry_after={retry_after}s"
                    logger.warning("Telegram 429 on attempt %d: sleeping %ds", attempt, retry_after)
                    if attempt < max_retries:
                        await asyncio.sleep(min(retry_after, 30))
                        continue
                    return False, last_err, attempt

                # Client errors (400/401/403/404) are usually permanent — don't hammer API
                if 400 <= resp.status_code < 500:
                    try:
                        desc = resp.json().get("description") or resp.text
                    except Exception:
                        desc = resp.text
                    return False, f"HTTP {resp.status_code}: {desc}", attempt

                last_err = f"HTTP {resp.status_code}: {resp.text[:200]}"
            except httpx.HTTPError as exc:
                detail = str(exc) or type(exc).__name__
                last_err = f"Ошибка сети: {detail}"
            except Exception as exc:
                last_err = f"Непредвиденная ошибка: {exc}"

            if attempt < max_retries:
                backoff = min(2 ** attempt, 10)
                await asyncio.sleep(backoff)

        return False, last_err, max_retries

    async def answer_callback_query(self, callback_query_id: str, text: str = "", show_alert: bool = False) -> bool:
        if not self.bot_token or not callback_query_id:
            return False
        payload: Dict[str, Any] = {"callback_query_id": str(callback_query_id), "show_alert": show_alert}
        if text:
            payload["text"] = text
        try:
            async with self._client() as client:
                resp = await client.post(f"{self.base_url}/answerCallbackQuery", json=payload)
                return resp.status_code == 200 and bool(resp.json().get("ok"))
        except Exception:
            return False

    async def _request(self, method: str, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        try:
            async with self._client() as client:
                resp = await client.request(method, f"{self.base_url}{path}", params=params)
                data = resp.json()
        except httpx.HTTPError as exc:
            detail = str(exc) or type(exc).__name__
            raise TelegramError(f"Ошибка сети при обращении к Telegram API: {detail}") from exc
        except ValueError as exc:
            raise TelegramError(f"Некорректный JSON от Telegram API: {exc}") from exc

        if not data.get("ok"):
            raise TelegramError(f"Telegram API: {data.get('description', 'Unknown error')}")
        return data
