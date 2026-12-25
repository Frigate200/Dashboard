import asyncio
import html
import logging
import socket
import ssl
import time
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import httpx

from app import db
from app.telegram_client import TelegramClient

logger = logging.getLogger(__name__)


def _check_ssl_expiry_sync(hostname: str, port: int = 443, timeout: float = 5.0) -> Tuple[Optional[int], Optional[str]]:
    """Return (days_left, iso_expiry) for an HTTPS endpoint, or (None, None) on failure."""
    ctx = ssl.create_default_context()
    try:
        with socket.create_connection((hostname, port), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=hostname) as ssock:
                cert = ssock.getpeercert()
        not_after = cert.get("notAfter") if cert else None
        if not not_after:
            return None, None
        exp = datetime.strptime(not_after, "%b %d %H:%M:%S %Y %Z").replace(tzinfo=timezone.utc)
        days_left = int((exp - datetime.now(timezone.utc)).total_seconds() // 86400)
        return days_left, exp.isoformat(timespec="seconds")
    except Exception:
        return None, None


class SiteMonitor:
    """Background HTTP/HTTPS uptime & SSL expiry monitor with Telegram alerts."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._last_checked: Dict[int, float] = {}

    def start(self) -> None:
        self._stop_event.clear()
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._run_loop(), name="site-monitor")
            logger.info("SiteMonitor background task started")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("SiteMonitor background task stopped")

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                sites = db.list_sites()
                now_m = time.monotonic()
                for site in sites:
                    if not site.get("enabled"):
                        continue
                    sid = int(site["id"])
                    interval = max(15, int(site.get("check_interval_sec") or 60))
                    if now_m - self._last_checked.get(sid, 0.0) >= interval:
                        self._last_checked[sid] = now_m
                        await self.check_site(sid, send_alerts=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("SiteMonitor loop error: %s", exc)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=10)
            except asyncio.TimeoutError:
                continue

    async def check_site(self, site_id: int, *, send_alerts: bool = True) -> Optional[Dict[str, Any]]:
        site = db.get_site(site_id)
        if not site:
            return None

        url = str(site["url"]).strip()
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        timeout_sec = max(2, min(60, int(site.get("timeout_sec") or 10)))
        expected = int(site.get("expected_status") or 200)
        verify_ssl = bool(site.get("verify_ssl", True))
        ssl_warn_days = int(site.get("ssl_warn_days") or 14)

        ok = False
        status_code: Optional[int] = None
        latency_ms: Optional[float] = None
        err_text = ""

        t0 = time.monotonic()
        try:
            async with httpx.AsyncClient(
                verify=verify_ssl,
                follow_redirects=True,
                timeout=float(timeout_sec),
                headers={"User-Agent": "ZabbixDashboard-SiteMonitor/1.0"},
            ) as client:
                resp = await client.get(url)
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            status_code = resp.status_code
            if status_code == expected or (expected == 200 and 200 <= status_code < 400):
                ok = True
            else:
                err_text = f"HTTP {status_code} (ожидался {expected})"
        except httpx.TimeoutException:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            err_text = f"Таймаут ({timeout_sec} с)"
        except httpx.HTTPError as exc:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            detail = str(exc) or type(exc).__name__
            err_text = detail[:200]
        except Exception as exc:
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            err_text = str(exc)[:200]

        ssl_days = site.get("last_ssl_days")
        ssl_exp = site.get("last_ssl_expires_at")
        parsed = urlparse(url)
        if parsed.scheme == "https" and parsed.hostname:
            port = parsed.port or 443
            d_left, d_iso = await asyncio.to_thread(_check_ssl_expiry_sync, parsed.hostname, port, 5.0)
            if d_left is not None:
                ssl_days = d_left
                ssl_exp = d_iso

        now_utc = datetime.now(timezone.utc)
        now_iso = now_utc.isoformat(timespec="seconds")
        now_ts = int(now_utc.timestamp())

        prev_fails = int(site.get("consecutive_fails") or 0)
        down_notified = bool(site.get("down_notified"))
        down_since = site.get("down_since")
        last_ssl_alert_date = site.get("last_ssl_alert_date")

        if ok:
            consecutive_fails = 0
            if send_alerts and down_notified:
                downtime_str = self._fmt_downtime(down_since, now_utc)
                await self._send_tg(
                    f"✅ <b>RECOVERY</b> · <code>[Сайты]</code>\n"
                    f"<b>Сайт:</b> {html.escape(site['name'])}\n"
                    f"<b>URL:</b> <code>{html.escape(url)}</code>\n"
                    f"<b>Статус:</b> HTTP {status_code} · {latency_ms:.0f} ms\n"
                    f"<b>Простой:</b> {downtime_str}\n"
                    f"<b>Время:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )
            down_notified = False
            down_since = None
        else:
            consecutive_fails = prev_fails + 1
            if not down_since:
                down_since = now_iso
            # Alert on 2 consecutive failures to avoid flapping
            if send_alerts and consecutive_fails >= 2 and not down_notified:
                down_notified = True
                await self._send_tg(
                    f"🔴 <b>CRITICAL ALERT</b> · <code>[Сайты]</code>\n"
                    f"<b>Сайт недоступен:</b> {html.escape(site['name'])}\n"
                    f"<b>URL:</b> <code>{html.escape(url)}</code>\n"
                    f"<b>Причина:</b> {html.escape(err_text or 'Ошибка проверки')}\n"
                    f"<b>Время:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
                )

        # SSL expiry warning once per day
        today_str = datetime.now().strftime("%Y-%m-%d")
        if (
            send_alerts
            and ssl_days is not None
            and ssl_days <= ssl_warn_days
            and last_ssl_alert_date != today_str
        ):
            last_ssl_alert_date = today_str
            sev = "🔴 <b>CRITICAL ALERT</b>" if ssl_days <= 3 else "🟠 <b>WARNING ALERT</b>"
            await self._send_tg(
                f"{sev} · <code>[Сайты / SSL]</code>\n"
                f"<b>Сайт:</b> {html.escape(site['name'])}\n"
                f"<b>URL:</b> <code>{html.escape(url)}</code>\n"
                f"<b>Сертификат истекает через:</b> <b>{ssl_days} дн.</b>\n"
                f"<b>Время:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            )

        db.save_site_check(
            site_id,
            ok=ok,
            status_code=status_code,
            latency_ms=latency_ms,
            ssl_days=ssl_days,
            ssl_expires_at=ssl_exp,
            error=err_text,
            checked_at_iso=now_iso,
            checked_at_ts=now_ts,
            consecutive_fails=consecutive_fails,
            down_notified=down_notified,
            down_since=down_since,
            last_ssl_alert_date=last_ssl_alert_date,
        )
        return db.get_site(site_id)

    async def _send_tg(self, text: str) -> None:
        settings = db.get_raw_settings()
        if not settings.get("telegram_enabled"):
            return
        token = (settings.get("telegram_bot_token") or "").strip()
        chat_id = str(settings.get("telegram_chat_id") or "").strip()
        thread_id = str(settings.get("telegram_thread_id") or "").strip() or None
        proxy = (settings.get("telegram_proxy") or "").strip() or None
        if not token or not chat_id:
            return
        tg = TelegramClient(token, proxy=proxy)
        await tg.send_message(chat_id=chat_id, text=text, thread_id=thread_id, max_retries=2)

    @staticmethod
    def _fmt_downtime(down_since_iso: Optional[str], now_utc: datetime) -> str:
        if not down_since_iso:
            return "—"
        try:
            dt = datetime.fromisoformat(down_since_iso)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            sec = max(0, int((now_utc - dt).total_seconds()))
        except Exception:
            return "—"
        if sec < 60:
            return f"{sec} сек"
        m, s = divmod(sec, 60)
        if m < 60:
            return f"{m} мин {s} сек"
        h, m = divmod(m, 60)
        return f"{h} ч {m} мин"
