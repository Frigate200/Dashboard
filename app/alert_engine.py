import asyncio
import html
import logging
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app import db
from app.telegram_client import TelegramClient
from app.zabbix_client import ZabbixClient, ZabbixError, _fetch_docker_containers_impl

logger = logging.getLogger(__name__)

SEVERITY_LABELS_RU = {
    0: "Не классифицировано",
    1: "Информация",
    2: "Предупреждение",
    3: "Средняя",
    4: "Высокая",
    5: "Чрезвычайная",
}


class AlertEngine:
    """Background polling & alerting engine with caching, dedup, cooldown, quiet hours, and recovery."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._bot_task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()
        self._last_tg_update_id: Optional[int] = None
        self._last_tg_token: str = ""
        self._last_digest_date: str = ""
        self._last_docker_snapshot: Optional[Dict[str, Any]] = None
        # In-memory sparkline history: hostid -> {"cpu": deque, "ram": deque}
        self._history: Dict[str, Dict[str, deque]] = {}
        # Fleet-wide average history for the overview charts
        self._overview: deque = deque(maxlen=120)

        # In-memory dashboard cache
        self.last_snapshot: Dict[str, Any] = {
            "hosts": [],
            "triggers": [],
            "updated_at": None,
            "error": None,
            "configured": False,
        }
        self._last_fetch_ts: float = 0.0
        self.last_poll_status: str = "idle"
        self.last_poll_error: str = ""

    def start(self) -> None:
        self._stop_event.clear()
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._run_loop(), name="zabbix-alert-engine")
            logger.info("AlertEngine background task started")
        if not self._bot_task or self._bot_task.done():
            self._bot_task = asyncio.create_task(self._run_telegram_bot_loop(), name="telegram-bot-commands")
            logger.info("Telegram bot /id command listener started")

    async def stop(self) -> None:
        self._stop_event.set()
        for t in (self._task, self._bot_task):
            if t:
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._task = None
        self._bot_task = None
        logger.info("AlertEngine background task stopped")

    async def _run_telegram_bot_loop(self) -> None:
        """Listen for /id command in Telegram via getUpdates and reply with chat_id/user_id/thread_id."""
        while not self._stop_event.is_set():
            try:
                settings = db.get_raw_settings()
                token = (settings.get("telegram_bot_token") or "").strip()
                proxy = (settings.get("telegram_proxy") or "").strip() or None
                if not token:
                    await asyncio.sleep(5)
                    continue

                if token != self._last_tg_token:
                    self._last_tg_token = token
                    self._last_tg_update_id = None

                tg_client = TelegramClient(token, proxy=proxy, timeout=15.0)
                offset = (self._last_tg_update_id + 1) if self._last_tg_update_id is not None else None
                updates = await tg_client.get_updates_raw(offset=offset, timeout=5, limit=20)

                for upd in updates:
                    uid = upd.get("update_id")
                    if isinstance(uid, int):
                        if self._last_tg_update_id is None or uid > self._last_tg_update_id:
                            self._last_tg_update_id = uid

                    cb = upd.get("callback_query")
                    if cb:
                        await self._handle_telegram_callback(tg_client, cb)
                        continue

                    msg = upd.get("message") or upd.get("channel_post") or {}
                    text = (msg.get("text") or "").strip()
                    if not text:
                        continue

                    cmd = text.split()[0].split("@")[0].lower()
                    chat = msg.get("chat") or {}
                    chat_id = chat.get("id")
                    if chat_id is None:
                        continue
                    thread_id = msg.get("message_thread_id")

                    if cmd == "/id":
                        from_user = msg.get("from") or {}
                        user_id = from_user.get("id")
                        chat_type = chat.get("type") or ""
                        chat_title = chat.get("title") or ""
                        lines = ["🆔 <b>Информация о чате и пользователе</b>"]
                        lines.append(f"<b>Chat ID:</b> <code>{html.escape(str(chat_id))}</code>")
                        if chat_title:
                            lines.append(f"<b>Чат:</b> {html.escape(str(chat_title))} ({html.escape(str(chat_type))})")
                        if thread_id is not None:
                            lines.append(f"<b>Thread ID (топик):</b> <code>{html.escape(str(thread_id))}</code>")
                        if user_id is not None:
                            lines.append(f"<b>Ваш User ID:</b> <code>{html.escape(str(user_id))}</code>")
                        reply_text = "\n".join(lines)
                    elif cmd in ("/status", "/статус"):
                        reply_text = self._build_status_message()
                    elif cmd in ("/disks", "/диски"):
                        reply_text = self._build_disks_message()
                    elif cmd in ("/containers", "/docker"):
                        reply_text = await self._build_containers_message()
                    elif cmd in ("/help", "/start"):
                        reply_text = (
                            "🤖 <b>Команды мониторинга</b>\n"
                            "/status — сводка по хостам, камерам и контейнерам\n"
                            "/disks — топ заполненных дисков\n"
                            "/containers — статус Docker-контейнеров\n"
                            "/id — узнать Chat ID и Thread ID"
                        )
                    else:
                        continue

                    ok, err, _attempts = await tg_client.send_message(
                        chat_id=str(chat_id),
                        text=reply_text,
                        thread_id=str(thread_id) if thread_id is not None else None,
                        max_retries=2,
                    )
                    if ok:
                        logger.info("Replied to %s in chat_id=%s", cmd, chat_id)
                    else:
                        logger.warning("Failed to reply to %s in chat_id=%s: %s", cmd, chat_id, err)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telegram /id listener error: %s", exc)
                await asyncio.sleep(5)
                continue

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=2)
            except asyncio.TimeoutError:
                continue

    async def get_dashboard_data(self, force_refresh: bool = False) -> Dict[str, Any]:
        settings = db.get_raw_settings()
        ttl = max(5, int(settings.get("cache_ttl_seconds") or 30))
        now_ts = time.monotonic()

        if force_refresh or (now_ts - self._last_fetch_ts >= ttl):
            await self.poll_once(evaluate_alerts=False)

        overrides = {o["hostid"]: o for o in db.list_host_overrides()}
        mutes = db.list_active_mutes()
        active_states = db.get_all_alert_states()

        # Compact Yucca summary attached only to the configured Yucca host (e.g. Dubr-Serv-Video)
        yucca_summary = None
        yucca_host_name = str(settings.get("yucca_host") or "Dubr-Serv-Video").strip().lower()
        if settings.get("yucca_enabled", True):
            ycams = db.yucca_list_cameras()
            if ycams:
                yg = db.yucca_get_meta("globals", {}) or {}
                off_list = [c for c in ycams if c.get("status") == "OFFLINE"]
                st_list = [c for c in ycams if c.get("status") == "STALE"]
                yucca_summary = {
                    "total": len(ycams),
                    "online": sum(1 for c in ycams if c.get("status") == "ONLINE"),
                    "offline": len(off_list),
                    "stale": len(st_list),
                    "offline_names": [c.get("cam_name") or f"cam-{c['cam_id']}" for c in off_list],
                    "stale_names": [c.get("cam_name") or f"cam-{c['cam_id']}" for c in st_list],
                    "license_expired": yg.get("license_expired"),
                    "license_days_left": yg.get("license_days_left"),
                }

        hosts_enriched = []
        for h in self.last_snapshot.get("hosts", []):
            hc = dict(h)
            hist = self._history.get(h["hostid"]) or {}
            hc["spark_cpu"] = list(hist.get("cpu", []))
            hc["spark_ram"] = list(hist.get("ram", []))
            hc["has_override"] = h["hostid"] in overrides
            hc["override"] = overrides.get(h["hostid"])
            hc["muted"] = any(
                m["scope"] == "all" or (m["scope"] == "host" and str(m.get("hostid")) == str(h["hostid"]))
                for m in mutes
            )
            if yucca_summary and (h.get("host", "").lower() == yucca_host_name or h.get("name", "").lower() == yucca_host_name):
                hc["yucca"] = yucca_summary
            hosts_enriched.append(hc)

        return {
            "configured": bool(settings.get("zabbix_url") and settings.get("zabbix_api_token")),
            "updated_at": self.last_snapshot.get("updated_at"),
            "error": self.last_snapshot.get("error"),
            "group_warning": self.last_snapshot.get("group_warning"),
            "hosts": hosts_enriched,
            "triggers": self.last_snapshot.get("triggers", []),
            "active_alerts": [
                s for s in active_states.values() if s.get("status") == "firing"
            ],
            "mutes": mutes,
            "overview": list(self._overview),
            "engine_status": self.last_poll_status,
            "engine_error": self.last_poll_error,
        }

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self.poll_once(evaluate_alerts=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_poll_status = "error"
                self.last_poll_error = str(exc)
                logger.exception("AlertEngine cycle failed: %s", exc)

            settings = db.get_raw_settings()
            interval = max(10, int(settings.get("poll_interval_seconds") or 60))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    async def poll_once(self, evaluate_alerts: bool = True) -> None:
        settings: Dict[str, Any] = {}
        snap: Optional[Dict[str, Any]] = None
        client: Optional[ZabbixClient] = None

        async with self._lock:
            settings = db.get_raw_settings()
            zbx_url = (settings.get("zabbix_url") or "").strip()
            zbx_token = (settings.get("zabbix_api_token") or "").strip()

            if not zbx_url or not zbx_token:
                self.last_snapshot = {
                    "hosts": [],
                    "triggers": [],
                    "updated_at": db.utc_now_iso(),
                    "error": None,
                    "configured": False,
                }
                self._last_fetch_ts = time.monotonic()
                self.last_poll_status = "unconfigured"
                self.last_poll_error = ""
                return

            client = ZabbixClient(
                url=zbx_url,
                api_token=zbx_token,
                auth_mode=settings.get("zabbix_auth_mode", "bearer"),
                verify_ssl=bool(settings.get("verify_ssl", True)),
            )
            try:
                snap = await client.fetch_dashboard_snapshot(settings.get("zabbix_host_group", ""))
                self.last_snapshot = {
                    "hosts": snap.get("hosts", []),
                    "triggers": snap.get("triggers", []),
                    "group_warning": snap.get("group_warning"),
                    "updated_at": db.utc_now_iso(),
                    "error": None,
                    "configured": True,
                }
                self._last_fetch_ts = time.monotonic()
                self.last_poll_status = "ok"
                self.last_poll_error = ""
                self._record_history(snap.get("hosts", []))
            except ZabbixError as exc:
                self.last_snapshot["error"] = str(exc)
                self.last_snapshot["updated_at"] = db.utc_now_iso()
                self.last_snapshot["configured"] = True
                self._last_fetch_ts = time.monotonic()
                self.last_poll_status = "error"
                self.last_poll_error = str(exc)
                logger.warning("Zabbix fetch error: %s", exc)
                return

        # Release lock before slow Docker/Telegram network calls so /api/dashboard never blocks
        if evaluate_alerts and snap is not None and client is not None:
            docker_snap = None
            try:
                docker_snap = await _fetch_docker_containers_impl(client)
                self._last_docker_snapshot = docker_snap
            except Exception as exc:
                logger.debug("Docker poll skipped: %s", exc)
            await self._evaluate_and_notify(settings, snap.get("hosts", []), snap.get("triggers", []), docker_snap=docker_snap)
            await self._maybe_send_morning_digest(settings)

    async def _handle_telegram_callback(self, tg_client: TelegramClient, cb: Dict[str, Any]) -> None:
        cb_id = str(cb.get("id") or "")
        data = str(cb.get("data") or "")
        if not data.startswith("mute:"):
            await tg_client.answer_callback_query(cb_id)
            return
        parts = data.split(":")
        if len(parts) != 3:
            await tg_client.answer_callback_query(cb_id, "Неверная команда", show_alert=True)
            return
        _, hostid, hours_s = parts
        try:
            hours = max(1, min(int(hours_s), 24))
        except ValueError:
            hours = 1
        host_name = next(
            (h.get("name", hostid) for h in self.last_snapshot.get("hosts", []) if str(h.get("hostid")) == str(hostid)),
            str(hostid),
        )
        muted_until = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")
        db.add_mute(
            scope="host",
            hostid=str(hostid),
            host_name=host_name,
            reason=f"Telegram Mute ({hours}ч)",
            muted_until=muted_until,
        )
        await tg_client.answer_callback_query(cb_id, f"🔇 {host_name} заглушён на {hours} ч", show_alert=False)
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        thread_id = msg.get("message_thread_id")
        if chat_id is not None:
            await tg_client.send_message(
                chat_id=str(chat_id),
                text=f"🔇 Хост <b>{html.escape(host_name)}</b> заглушён на <b>{hours} ч</b> (из Telegram).",
                thread_id=str(thread_id) if thread_id is not None else None,
                max_retries=1,
            )

    def _build_status_message(self) -> str:
        hosts = self.last_snapshot.get("hosts") or []
        triggers = self.last_snapshot.get("triggers") or []
        up = sum(1 for h in hosts if h.get("availability_status") == "up")
        down = [h for h in hosts if h.get("availability_status") == "down"]
        lines = [
            "📊 <b>Статус инфраструктуры</b>",
            f"<b>Хосты:</b> {up} / {len(hosts)} UP" + (f" (DOWN: {len(down)})" if down else ""),
        ]
        if down:
            names = ", ".join(html.escape(h["name"]) for h in down[:8])
            lines.append(f"🔴 <b>Недоступны:</b> {names}")
        lines.append(f"<b>Активные триггеры Zabbix:</b> {len(triggers)}")
        try:
            ycams = db.yucca_list_cameras()
            if ycams:
                yon = sum(1 for c in ycams if c.get("status") == "ONLINE")
                yoff = [c for c in ycams if c.get("status") == "OFFLINE"]
                lines.append(f"<b>Камеры Yucca:</b> {yon} / {len(ycams)} в сети")
                if yoff:
                    ynames = ", ".join(html.escape(c.get("cam_name") or f"cam-{c['cam_id']}") for c in yoff[:8])
                    lines.append(f"📹 <b>Офлайн:</b> {ynames}")
        except Exception:
            pass
        ds = self._last_docker_snapshot
        if ds and ds.get("summary"):
            s = ds["summary"]
            lines.append(
                f"<b>Docker-контейнеры:</b> {s.get('running', 0)} / {s.get('total', 0)} running"
                + (f" (stopped: {s.get('stopped', 0)})" if s.get("stopped") else "")
            )
        try:
            sites = db.list_sites()
            if sites:
                sup = sum(1 for x in sites if x.get("last_status") == "up")
                sdown = [x for x in sites if x.get("last_status") == "down"]
                lines.append(f"<b>Сайты:</b> {sup} / {len(sites)} UP" + (f" (DOWN: {len(sdown)})" if sdown else ""))
                if sdown:
                    lines.append("🌐 <b>Недоступны:</b> " + ", ".join(html.escape(x["name"]) for x in sdown[:8]))
        except Exception:
            pass
        lines.append(f"<i>{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</i>")
        return "\n".join(lines)

    def _build_disks_message(self) -> str:
        entries = []
        for h in self.last_snapshot.get("hosts") or []:
            for d in h.get("disks") or []:
                pct = d.get("used_pct")
                if pct is None:
                    continue
                fb = d.get("free_bytes")
                tb = d.get("total_bytes")
                entries.append((pct, h.get("name", ""), d.get("mount", ""), fb, tb))
        entries.sort(key=lambda x: x[0], reverse=True)
        if not entries:
            return "💾 Нет данных по дискам."
        lines = ["💾 <b>Топ заполненных дисков</b>"]
        for pct, hname, mount, fb, tb in entries[:10]:
            icon = "🔴" if pct >= 90 else ("🟠" if pct >= 80 else "🟢")
            extra = ""
            if fb is not None:
                extra = f" · свободно {fb / (1024 ** 3):.1f} GiB"
            lines.append(f"{icon} <b>{html.escape(hname)}</b> <code>{html.escape(mount)}</code> — <b>{pct:.1f}%</b>{extra}")
        return "\n".join(lines)

    async def _build_containers_message(self) -> str:
        ds = self._last_docker_snapshot
        if not ds:
            settings = db.get_raw_settings()
            zbx_url = (settings.get("zabbix_url") or "").strip()
            zbx_token = (settings.get("zabbix_api_token") or "").strip()
            if zbx_url and zbx_token:
                try:
                    c = ZabbixClient(
                        url=zbx_url,
                        api_token=zbx_token,
                        auth_mode=settings.get("zabbix_auth_mode", "bearer"),
                        verify_ssl=bool(settings.get("verify_ssl", True)),
                    )
                    ds = await _fetch_docker_containers_impl(c)
                    self._last_docker_snapshot = ds
                except Exception as exc:
                    return f"🐳 Ошибка опроса Docker: {html.escape(str(exc))}"
        if not ds or not ds.get("containers"):
            return "🐳 Docker-контейнеры не найдены."
        s = ds["summary"]
        lines = [f"🐳 <b>Docker-контейнеры:</b> {s['running']} / {s['total']} running"]
        bad = [c for c in ds["containers"] if not c["running"] or c["restarting"] or c["oom_killed"]]
        if bad:
            lines.append("<b>Проблемные:</b>")
            for c in bad[:10]:
                lines.append(f"🔴 <code>{html.escape(c['name'])}</code> ({html.escape(c['host_name'])}) — {html.escape(c['status'])}")
        top_ram = sorted(
            [c for c in ds["containers"] if c.get("memory_bytes")],
            key=lambda x: x["memory_bytes"],
            reverse=True,
        )[:5]
        if top_ram:
            lines.append("<b>Топ по RAM:</b>")
            for c in top_ram:
                mb = c["memory_bytes"] / (1024 ** 2)
                val_s = f"{mb / 1024:.2f} GiB" if mb >= 1024 else f"{mb:.0f} MiB"
                lines.append(f"• <code>{html.escape(c['name'])}</code> — {val_s} (CPU {c['cpu_pct'] or 0:.1f}%)")
        return "\n".join(lines)

    async def _maybe_send_morning_digest(self, settings: Dict[str, Any]) -> None:
        if not settings.get("telegram_enabled"):
            return
        now_local = datetime.now()
        today = now_local.strftime("%Y-%m-%d")
        # Send once daily around 09:00-09:15 local time
        if now_local.hour != 9 or now_local.minute > 15 or self._last_digest_date == today:
            return
        self._last_digest_date = today
        chat_id = str(settings.get("telegram_chat_id", "")).strip()
        thread_id = str(settings.get("telegram_thread_id", "")).strip() or None
        token = (settings.get("telegram_bot_token") or "").strip()
        if not chat_id or not token:
            return
        tg = TelegramClient(token, proxy=settings.get("telegram_proxy") or None)
        text = "☀️ <b>Утренний дайджест</b>\n\n" + self._build_status_message() + "\n\n" + self._build_disks_message()
        await tg.send_message(chat_id=chat_id, text=text, thread_id=thread_id, max_retries=2)

    def _record_history(self, hosts: List[Dict[str, Any]]) -> None:
        seen = set()
        for h in hosts:
            hid = h["hostid"]
            seen.add(hid)
            bucket = self._history.setdefault(hid, {"cpu": deque(maxlen=60), "ram": deque(maxlen=60)})
            if h.get("cpu_pct") is not None:
                bucket["cpu"].append(h["cpu_pct"])
            if h.get("ram_pct") is not None:
                bucket["ram"].append(h["ram_pct"])
        for hid in list(self._history.keys()):
            if hid not in seen:
                del self._history[hid]
        cpus = [h["cpu_pct"] for h in hosts if h.get("cpu_pct") is not None]
        rams = [h["ram_pct"] for h in hosts if h.get("ram_pct") is not None]
        if cpus or rams:
            self._overview.append({
                "t": int(time.time()),
                "cpu": round(sum(cpus) / len(cpus), 1) if cpus else None,
                "ram": round(sum(rams) / len(rams), 1) if rams else None,
            })

    async def _evaluate_and_notify(
        self,
        settings: Dict[str, Any],
        hosts: List[Dict[str, Any]],
        triggers: List[Dict[str, Any]],
        docker_snap: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = datetime.now(timezone.utc)
        now_iso = now.isoformat(timespec="seconds")

        overrides = {o["hostid"]: o for o in db.list_host_overrides()}
        hosts_map = {h["hostid"]: h for h in hosts}

        # Collect currently violated conditions keyed by {hostid}:{metric_or_trigger}:{severity}
        detected: Dict[str, Dict[str, Any]] = {}

        for h in hosts:
            hid = h["hostid"]
            ov = overrides.get(hid) or {}
            if ov.get("alerts_disabled"):
                continue

            cpu_warn = _pick(ov.get("cpu_warn"), settings.get("cpu_warn", 80.0))
            cpu_crit = _pick(ov.get("cpu_crit"), settings.get("cpu_crit", 95.0))
            ram_warn = _pick(ov.get("ram_warn"), settings.get("ram_warn", 85.0))
            ram_crit = _pick(ov.get("ram_crit"), settings.get("ram_crit", 95.0))
            disk_warn = _pick(ov.get("disk_warn"), settings.get("disk_warn", 85.0))
            disk_crit = _pick(ov.get("disk_crit"), settings.get("disk_crit", 95.0))
            host_down_enabled = _pick(ov.get("host_down_enabled"), settings.get("host_down_enabled", True))

            # Host down / Agent down
            if host_down_enabled and h.get("availability_status") == "down":
                metric = "host_down"
                severity = "critical"
                key = f"{hid}:{metric}:{severity}"
                detected[key] = {
                    "dedup_key": key,
                    "hostid": hid,
                    "host_name": h["name"],
                    "host_ip": h.get("ip", ""),
                    "metric_or_trigger": "Недоступность хоста (нет связи с агентом)",
                    "severity": severity,
                    "value": "DOWN",
                    "threshold": "UP",
                }

            # CPU
            cpu = h.get("cpu_pct")
            if cpu is not None:
                sev = _eval_threshold(cpu, cpu_warn, cpu_crit)
                if sev:
                    thr = cpu_crit if sev == "critical" else cpu_warn
                    key = f"{hid}:cpu:{sev}"
                    detected[key] = {
                        "dedup_key": key,
                        "hostid": hid,
                        "host_name": h["name"],
                        "host_ip": h.get("ip", ""),
                        "metric_or_trigger": "Нагрузка процессора (CPU)",
                        "severity": sev,
                        "value": f"{cpu:.1f}%",
                        "threshold": f"{thr:.1f}%",
                    }

            # RAM
            ram = h.get("ram_pct")
            if ram is not None:
                sev = _eval_threshold(ram, ram_warn, ram_crit)
                if sev:
                    thr = ram_crit if sev == "critical" else ram_warn
                    key = f"{hid}:ram:{sev}"
                    detected[key] = {
                        "dedup_key": key,
                        "hostid": hid,
                        "host_name": h["name"],
                        "host_ip": h.get("ip", ""),
                        "metric_or_trigger": "Использование оперативной памяти (RAM)",
                        "severity": sev,
                        "value": f"{ram:.1f}%",
                        "threshold": f"{thr:.1f}%",
                    }

            # Disks
            for disk in h.get("disks", []):
                used = disk.get("used_pct")
                if used is None:
                    continue
                sev = _eval_threshold(used, disk_warn, disk_crit)
                if sev:
                    mount = disk.get("mount", "/")
                    thr = disk_crit if sev == "critical" else disk_warn
                    key = f"{hid}:disk({mount}):{sev}"
                    free_b = disk.get("free_bytes")
                    total_b = disk.get("total_bytes")
                    if free_b is not None and total_b:
                        val_text = f"{used:.1f}% (свободно {free_b / (1024 ** 3):.1f} GiB из {total_b / (1024 ** 3):.1f} GiB)"
                    elif free_b is not None:
                        val_text = f"{used:.1f}% (свободно {free_b / (1024 ** 3):.1f} GiB)"
                    else:
                        val_text = f"{used:.1f}%"
                    detected[key] = {
                        "dedup_key": key,
                        "hostid": hid,
                        "host_name": h["name"],
                        "host_ip": h.get("ip", ""),
                        "metric_or_trigger": f"Занятое место на диске {mount}",
                        "severity": sev,
                        "value": val_text,
                        "threshold": f"{thr:.1f}%",
                    }

        # Docker container health alerts
        if docker_snap and docker_snap.get("containers"):
            for c in docker_snap["containers"]:
                hid = str(c.get("hostid") or "")
                cname = c.get("name") or ""
                if not hid or not cname:
                    continue
                ov = overrides.get(hid) or {}
                if ov.get("alerts_disabled"):
                    continue
                if c.get("oom_killed") or c.get("dead") or not c.get("running") or c.get("restarting"):
                    sev = "critical" if (c.get("oom_killed") or c.get("dead") or not c.get("running")) else "warning"
                    status_label = "OOM killed" if c.get("oom_killed") else c.get("status", "exited")
                    key = f"{hid}:docker({cname}):{sev}"
                    detected[key] = {
                        "dedup_key": key,
                        "hostid": hid,
                        "host_name": c.get("host_name") or hid,
                        "host_ip": c.get("host_ip") or "",
                        "metric_or_trigger": f"Состояние Docker-контейнера {cname}",
                        "severity": sev,
                        "value": status_label,
                        "threshold": "running",
                        "source": "docker",
                    }

        # Active Zabbix triggers
        if settings.get("trigger_alerts_enabled", True):
            for t in triggers:
                hid = t["hostid"]
                ov = overrides.get(hid) or {}
                if ov.get("alerts_disabled"):
                    continue
                min_sev = int(_pick(ov.get("trigger_min_severity"), settings.get("trigger_min_severity", 3)))
                prio = int(t.get("priority", 0))
                if prio < min_sev:
                    continue
                sev = "critical" if prio >= 4 else "warning"
                tid = t["triggerid"]
                key = f"{hid}:trigger_{tid}:{sev}"
                hinfo = hosts_map.get(hid, {})
                detected[key] = {
                    "dedup_key": key,
                    "source": "zabbix",
                    "hostid": hid,
                    "host_name": t.get("host_name") or hinfo.get("name", hid),
                    "host_ip": t.get("host_ip") or hinfo.get("ip", ""),
                    "metric_or_trigger": f"{t.get('description', tid)}",
                    "severity": sev,
                    "value": SEVERITY_LABELS_RU.get(prio, str(prio)),
                    "threshold": f">= {SEVERITY_LABELS_RU.get(min_sev, str(min_sev))}",
                }

        # Custom user-defined alert rules (e.g. disk_free_gb < 30 on /backup)
        unit_divisor = float(1000 ** 3) if settings.get("units") == "decimal" else float(1024 ** 3)
        gb_label = "GB" if settings.get("units") == "decimal" else "GiB"
        custom_rules = [r for r in db.list_custom_rules() if r.get("enabled")]
        for rule in custom_rules:
            rid = rule["id"]
            r_hostid = rule.get("hostid") or ""
            r_metric = rule["metric"]
            r_mount = (rule.get("mount_point") or "").strip()
            r_op = rule["operator"]
            r_thr = float(rule["threshold"])
            r_sev = rule.get("severity") or "warning"
            r_name = rule.get("name") or f"Правило #{rid}"
            r_note = (rule.get("message_template") or "").strip()

            target_hosts = [h for h in hosts if not r_hostid or str(h["hostid"]) == str(r_hostid)]
            for h in target_hosts:
                hid = h["hostid"]
                ov = overrides.get(hid) or {}
                if ov.get("alerts_disabled"):
                    continue

                if r_metric == "cpu_pct":
                    val = h.get("cpu_pct")
                    if val is not None and _compare(val, r_op, r_thr):
                        key = f"{hid}:custom_{rid}:cpu:{r_sev}"
                        detected[key] = {
                            "dedup_key": key,
                            "hostid": hid,
                            "host_name": h["name"],
                            "host_ip": h.get("ip", ""),
                            "metric_or_trigger": f"{r_name} (нагрузка процессора CPU)",
                            "severity": r_sev,
                            "value": f"{val:.1f}%",
                            "threshold": f"{r_op} {r_thr:.1f}%",
                            "note": r_note,
                        }
                elif r_metric == "ram_pct":
                    val = h.get("ram_pct")
                    if val is not None and _compare(val, r_op, r_thr):
                        key = f"{hid}:custom_{rid}:ram:{r_sev}"
                        detected[key] = {
                            "dedup_key": key,
                            "hostid": hid,
                            "host_name": h["name"],
                            "host_ip": h.get("ip", ""),
                            "metric_or_trigger": f"{r_name} (использование RAM)",
                            "severity": r_sev,
                            "value": f"{val:.1f}%",
                            "threshold": f"{r_op} {r_thr:.1f}%",
                            "note": r_note,
                        }
                elif r_metric in ("disk_free_gb", "disk_used_pct"):
                    for disk in h.get("disks", []):
                        mount = disk.get("mount") or ""
                        if r_mount and mount.lower() != r_mount.lower():
                            continue
                        if r_metric == "disk_free_gb":
                            fb = disk.get("free_bytes")
                            if fb is None:
                                continue
                            val = fb / unit_divisor
                            if _compare(val, r_op, r_thr):
                                key = f"{hid}:custom_{rid}:disk_free({mount}):{r_sev}"
                                detected[key] = {
                                    "dedup_key": key,
                                    "hostid": hid,
                                    "host_name": h["name"],
                                    "host_ip": h.get("ip", ""),
                                    "metric_or_trigger": f"{r_name} (свободное место на диске {mount})",
                                    "severity": r_sev,
                                    "value": f"{val:.1f} {gb_label}",
                                    "threshold": f"{r_op} {r_thr:.1f} {gb_label}",
                                    "note": r_note,
                                }
                        else:
                            used = disk.get("used_pct")
                            if used is None:
                                continue
                            if _compare(used, r_op, r_thr):
                                key = f"{hid}:custom_{rid}:disk_used({mount}):{r_sev}"
                                detected[key] = {
                                    "dedup_key": key,
                                    "hostid": hid,
                                    "host_name": h["name"],
                                    "host_ip": h.get("ip", ""),
                                    "metric_or_trigger": f"{r_name} (занятое место на диске {mount})",
                                    "severity": r_sev,
                                    "value": f"{used:.1f}%",
                                    "threshold": f"{r_op} {r_thr:.1f}%",
                                    "note": r_note,
                                }

        existing_states = db.get_all_alert_states()
        for_seconds = max(0, int(settings.get("for_minutes", 2))) * 60
        cooldown_seconds = max(60, int(settings.get("cooldown_minutes", 30)) * 60)
        tg_enabled = bool(settings.get("telegram_enabled", False))
        send_recovery = bool(settings.get("telegram_send_recovery", True))
        quiet_active, quiet_mode = _check_quiet_hours(settings)

        tg_client = TelegramClient(
            settings.get("telegram_bot_token", ""),
            proxy=settings.get("telegram_proxy") or None,
        )
        chat_id = str(settings.get("telegram_chat_id", "")).strip()
        thread_id = str(settings.get("telegram_thread_id", "")).strip() or None
        zbx_url = (settings.get("zabbix_url") or "").strip().rstrip("/")

        # Handle active/new alerts
        for key, alert in detected.items():
            prev = existing_states.get(key)
            first_seen_raw = prev.get("first_seen_at") if prev else None
            first_seen_dt = _parse_iso(first_seen_raw) if first_seen_raw else now
            duration_sec = max(0, int((now - first_seen_dt).total_seconds()))
            last_notified_raw = prev.get("last_notified_at") if prev else None
            last_notified_dt = _parse_iso(last_notified_raw) if last_notified_raw else None
            firing_notified = bool(prev.get("firing_notified")) if prev else False

            new_state = {
                "dedup_key": key,
                "hostid": alert["hostid"],
                "host_name": alert["host_name"],
                "metric_or_trigger": alert["metric_or_trigger"],
                "severity": alert["severity"],
                "status": "firing" if duration_sec >= for_seconds else "pending",
                "first_seen_at": first_seen_dt.isoformat(timespec="seconds"),
                "last_seen_at": now_iso,
                "last_notified_at": prev.get("last_notified_at") if prev else None,
                "last_value": alert["value"],
                "threshold": alert["threshold"],
                "firing_notified": firing_notified,
            }

            should_notify = (
                duration_sec >= for_seconds
                and (
                    last_notified_dt is None
                    or (now - last_notified_dt).total_seconds() >= cooldown_seconds
                )
            )

            if should_notify:
                muted = db.is_muted(alert["hostid"])
                suppressed_by_quiet = quiet_active and (
                    quiet_mode == "pause_all"
                    or (quiet_mode == "critical_only" and alert["severity"] != "critical")
                )
                msg_text = _format_alert_html(
                    event_type="ALERT",
                    alert=alert,
                    duration_sec=duration_sec,
                    zbx_url=zbx_url,
                )

                if muted:
                    db.add_alert_history(
                        dedup_key=key,
                        event_type="ALERT",
                        hostid=alert["hostid"],
                        host_name=alert["host_name"],
                        host_ip=alert["host_ip"],
                        metric_or_trigger=alert["metric_or_trigger"],
                        severity=alert["severity"],
                        value=alert["value"],
                        threshold=alert["threshold"],
                        message=msg_text,
                        delivery_status="suppressed_mute",
                        error_message=muted.get("reason") or "Заглушено (mute)",
                        attempts=0,
                    )
                    new_state["last_notified_at"] = now_iso
                elif suppressed_by_quiet:
                    # Do NOT mark last_notified_at — once quiet hours end,
                    # any alert that is still active will be sent immediately.
                    if not prev or prev.get("status") != "quiet":
                        db.add_alert_history(
                            dedup_key=key,
                            event_type="ALERT",
                            hostid=alert["hostid"],
                            host_name=alert["host_name"],
                            host_ip=alert["host_ip"],
                            metric_or_trigger=alert["metric_or_trigger"],
                            severity=alert["severity"],
                            value=alert["value"],
                            threshold=alert["threshold"],
                            message=msg_text,
                            delivery_status="suppressed_quiet",
                            error_message="Окно тишины — будет отправлено после окончания",
                            attempts=0,
                        )
                    new_state["status"] = "quiet"
                elif not tg_enabled:
                    db.add_alert_history(
                        dedup_key=key,
                        event_type="ALERT",
                        hostid=alert["hostid"],
                        host_name=alert["host_name"],
                        host_ip=alert["host_ip"],
                        metric_or_trigger=alert["metric_or_trigger"],
                        severity=alert["severity"],
                        value=alert["value"],
                        threshold=alert["threshold"],
                        message=msg_text,
                        delivery_status="disabled",
                        error_message="Отправка Telegram отключена",
                        attempts=0,
                    )
                    new_state["last_notified_at"] = now_iso
                else:
                    reply_markup = None
                    if alert.get("hostid"):
                        hid_s = str(alert["hostid"])
                        reply_markup = {
                            "inline_keyboard": [[
                                {"text": "🔇 Mute 1ч", "callback_data": f"mute:{hid_s}:1"},
                                {"text": "🔇 Mute 4ч", "callback_data": f"mute:{hid_s}:4"},
                            ]]
                        }
                    ok, err, attempts = await tg_client.send_message(
                        chat_id=chat_id,
                        text=msg_text,
                        thread_id=thread_id,
                        reply_markup=reply_markup,
                    )
                    db.add_alert_history(
                        dedup_key=key,
                        event_type="ALERT",
                        hostid=alert["hostid"],
                        host_name=alert["host_name"],
                        host_ip=alert["host_ip"],
                        metric_or_trigger=alert["metric_or_trigger"],
                        severity=alert["severity"],
                        value=alert["value"],
                        threshold=alert["threshold"],
                        message=msg_text,
                        delivery_status="sent" if ok else "failed",
                        error_message=err,
                        attempts=attempts,
                    )
                    if ok:
                        new_state["last_notified_at"] = now_iso
                        new_state["firing_notified"] = True
                    # Avoid bursting Telegram API when multiple alerts fire at once
                    await asyncio.sleep(0.4)

            db.upsert_alert_state(new_state)

        # Handle resolved alerts (RECOVERY)
        for key, prev in existing_states.items():
            if key in detected:
                continue
            was_notified = bool(prev.get("firing_notified"))
            first_seen_dt = _parse_iso(prev.get("first_seen_at"))
            duration_sec = max(0, int((now - first_seen_dt).total_seconds()))

            if was_notified and send_recovery and tg_enabled:
                hinfo = hosts_map.get(prev["hostid"], {})
                rec_alert = {
                    "dedup_key": key,
                    "hostid": prev["hostid"],
                    "host_name": prev.get("host_name") or hinfo.get("name", prev["hostid"]),
                    "host_ip": hinfo.get("ip", ""),
                    "metric_or_trigger": prev.get("metric_or_trigger", key),
                    "severity": prev.get("severity", "warning"),
                    "value": "OK",
                    "threshold": prev.get("threshold", ""),
                }
                msg_text = _format_alert_html(
                    event_type="RECOVERY",
                    alert=rec_alert,
                    duration_sec=duration_sec,
                    zbx_url=zbx_url,
                )
                ok, err, attempts = await tg_client.send_message(
                    chat_id=chat_id,
                    text=msg_text,
                    thread_id=thread_id,
                )
                db.add_alert_history(
                    dedup_key=key,
                    event_type="RECOVERY",
                    hostid=rec_alert["hostid"],
                    host_name=rec_alert["host_name"],
                    host_ip=rec_alert["host_ip"],
                    metric_or_trigger=rec_alert["metric_or_trigger"],
                    severity=rec_alert["severity"],
                    value="OK",
                    threshold=rec_alert["threshold"],
                    message=msg_text,
                    delivery_status="sent" if ok else "failed",
                    error_message=err,
                    attempts=attempts,
                )
            db.delete_alert_state(key)


def _pick(override_val: Any, default_val: Any) -> Any:
    return default_val if override_val is None else override_val


def _eval_threshold(value: float, warn: float, crit: float) -> Optional[str]:
    if value >= float(crit):
        return "critical"
    if value >= float(warn):
        return "warning"
    return None


def _compare(value: float, operator: str, threshold: float) -> bool:
    if operator == "<":
        return value < threshold
    if operator == "<=":
        return value <= threshold
    if operator == ">":
        return value > threshold
    if operator == ">=":
        return value >= threshold
    return False


def _parse_iso(ts: Optional[str]) -> datetime:
    if not ts:
        return datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(ts)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return datetime.now(timezone.utc)


def _check_quiet_hours(settings: Dict[str, Any]) -> Tuple[bool, str]:
    if not settings.get("quiet_hours_enabled"):
        return False, ""
    mode = str(settings.get("quiet_hours_mode") or "critical_only")
    start_s = str(settings.get("quiet_hours_start") or "02:00")
    end_s = str(settings.get("quiet_hours_end") or "06:00")
    try:
        sh, sm = map(int, start_s.split(":"))
        eh, em = map(int, end_s.split(":"))
    except ValueError:
        return False, mode

    now_local = datetime.now()
    cur_m = now_local.hour * 60 + now_local.minute
    start_m = sh * 60 + sm
    end_m = eh * 60 + em

    if start_m <= end_m:
        active = start_m <= cur_m < end_m
    else:
        # Crosses midnight, e.g. 22:00 - 06:00
        active = cur_m >= start_m or cur_m < end_m
    return active, mode


def _fmt_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds} сек"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} мин {sec} сек"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} ч {minutes} мин"


def _source_tag(dedup_key: str, explicit_source: Optional[str] = None) -> str:
    if explicit_source == "docker" or ":docker(" in dedup_key:
        return "[Docker]"
    if explicit_source == "zabbix" or ":trigger_" in dedup_key:
        return "[Zabbix]"
    if explicit_source == "custom" or ":custom_" in dedup_key:
        return "[Своё правило]"
    return "[Порог]"


def _format_alert_html(
    *,
    event_type: str,
    alert: Dict[str, Any],
    duration_sec: int,
    zbx_url: str,
) -> str:
    e = html.escape
    if event_type == "RECOVERY":
        base_header = "✅ <b>RECOVERY</b>"
    elif alert["severity"] == "critical":
        base_header = "🔴 <b>CRITICAL ALERT</b>"
    else:
        base_header = "🟠 <b>WARNING ALERT</b>"

    tag = _source_tag(str(alert.get("dedup_key") or ""), alert.get("source"))
    header = f"{base_header} · <code>{e(tag)}</code>"

    host_line = f"<b>Хост:</b> {e(str(alert['host_name']))}"
    if alert.get("host_ip"):
        host_line += f" (<code>{e(str(alert['host_ip']))}</code>)"

    lines = [
        header,
        host_line,
        f"<b>Метрика:</b> {e(str(alert['metric_or_trigger']))}",
        f"<b>Значение:</b> <code>{e(str(alert['value']))}</code> (порог: <code>{e(str(alert['threshold']))}</code>)",
        f"<b>Длительность:</b> {_fmt_duration(duration_sec)}",
        f"<b>Время:</b> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
    ]
    if alert.get("note"):
        lines.append(f"<b>Комментарий:</b> {e(str(alert['note']))}")
    return "\n".join(lines)
