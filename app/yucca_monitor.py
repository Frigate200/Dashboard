import asyncio
import html
import json
import logging
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app import db
from app.telegram_client import TelegramClient
from app.zabbix_client import ZabbixClient, ZabbixError

logger = logging.getLogger(__name__)


class YuccaMonitor:
    """Background monitor & alerting engine for Yucca cameras via Zabbix JSON-RPC API."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stop_event = asyncio.Event()
        self._lock = asyncio.Lock()

    def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop_event.clear()
        self._task = asyncio.create_task(self._run_loop(), name="yucca-monitor")
        logger.info("YuccaMonitor background task started")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("YuccaMonitor background task stopped")

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                settings = db.get_raw_settings()
                if settings.get("yucca_enabled", True):
                    await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("YuccaMonitor cycle error: %s", exc)
                db.yucca_set_meta("sync_status", {
                    "ok": False,
                    "error": str(exc),
                    "checked_at": db.utc_now_iso(),
                })

            settings = db.get_raw_settings()
            interval = max(15, int(settings.get("yucca_poll_seconds") or 30))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval)
            except asyncio.TimeoutError:
                continue

    def get_status(self) -> Dict[str, Any]:
        settings = db.get_raw_settings()
        cameras = db.yucca_list_cameras()
        # Sort: OFFLINE first, then STALE, then ONLINE, then numeric cam_id
        order = {"OFFLINE": 0, "STALE": 1, "ONLINE": 2}
        cameras.sort(key=lambda c: (order.get(c.get("status", "STALE"), 3), _cam_sort_key(c.get("cam_id", ""))))

        online = sum(1 for c in cameras if c.get("status") == "ONLINE")
        offline = sum(1 for c in cameras if c.get("status") == "OFFLINE")
        stale = sum(1 for c in cameras if c.get("status") == "STALE")
        total = len(cameras)

        sync = db.yucca_get_meta("sync_status", {"ok": None, "error": "", "checked_at": None, "last_ok_at": None})
        globals_data = db.yucca_get_meta("globals", {})
        incidents = db.yucca_list_incidents(limit=100)
        open_incidents = sum(1 for i in incidents if i.get("status") == "OPEN")

        return {
            "enabled": bool(settings.get("yucca_enabled", True)),
            "host": settings.get("yucca_host") or "Dubr-Serv-Video",
            "config": {
                "poll_seconds": int(settings.get("yucca_poll_seconds") or 30),
                "down_polls": int(settings.get("yucca_down_polls") or 2),
                "stale_seconds": int(settings.get("yucca_stale_seconds") or 180),
                "burst_threshold": int(settings.get("yucca_burst_threshold") or 5),
                "reminder_minutes": int(settings.get("yucca_reminder_minutes") or 60),
                "archive_low_hours": float(settings.get("yucca_archive_low_hours") or 0.0),
            },
            "sync": sync,
            "globals": globals_data,
            "counts": {
                "total": total,
                "online": online,
                "offline": offline,
                "stale": stale,
                "problem": offline + stale,
                "open_incidents": open_incidents,
            },
            "cameras": cameras,
            "incidents": incidents,
        }

    async def poll_once(self) -> Dict[str, Any]:
        async with self._lock:
            settings = db.get_raw_settings()
            zbx_url = (settings.get("zabbix_url") or "").strip()
            zbx_token = (settings.get("zabbix_api_token") or "").strip()
            host_name = (settings.get("yucca_host") or "Dubr-Serv-Video").strip()
            now_ts = int(time.time())
            now_iso = db.utc_now_iso()

            if not zbx_url or not zbx_token:
                status = {
                    "ok": False,
                    "error": "Zabbix API не настроен",
                    "checked_at": now_iso,
                    "last_ok_at": (db.yucca_get_meta("sync_status") or {}).get("last_ok_at"),
                }
                db.yucca_set_meta("sync_status", status)
                return self.get_status()

            client = ZabbixClient(
                url=zbx_url,
                api_token=zbx_token,
                auth_mode=settings.get("zabbix_auth_mode", "bearer"),
                verify_ssl=bool(settings.get("verify_ssl", True)),
            )

            # Fetch live host & items — if ANY Zabbix call fails, DO NOT mark cameras offline!
            try:
                hosts = await client.call(
                    "host.get",
                    {"output": ["hostid", "host", "name"], "filter": {"host": [host_name]}},
                ) or []
                if not hosts:
                    hosts = await client.call(
                        "host.get",
                        {"output": ["hostid", "host", "name"], "search": {"name": host_name}},
                    ) or []
                if not hosts:
                    raise ZabbixError(f"Узел «{host_name}» не найден в Zabbix")

                hostid = str(hosts[0]["hostid"])
                items = await client.call(
                    "item.get",
                    {
                        "output": ["itemid", "name", "key_", "description", "lastvalue", "lastclock", "units", "status", "state"],
                        "selectTags": "extend",
                        "hostids": [hostid],
                        "search": {"key_": "yucca."},
                    },
                ) or []
            except ZabbixError as exc:
                prev_sync = db.yucca_get_meta("sync_status") or {}
                db.yucca_set_meta("sync_status", {
                    "ok": False,
                    "error": str(exc),
                    "checked_at": now_iso,
                    "last_ok_at": prev_sync.get("last_ok_at"),
                    "hostid": prev_sync.get("hostid"),
                })
                logger.warning("Yucca Zabbix sync failed (no false camera alerts emitted): %s", exc)
                return self.get_status()

            # Load fallback directory (SQLite + optional JSON file)
            sqlite_dir = db.yucca_get_directory()
            file_dir = _load_json_directory(settings.get("yucca_cameras_json") or "")

            prev_cams = {str(c["cam_id"]): c for c in db.yucca_list_cameras()}
            prev_globals = db.yucca_get_meta("globals") or {}

            # Parse global & per-camera items
            raw_globals: Dict[str, Any] = {
                "license_expired": None,
                "license_expires_at": None,
                "license_expires_iso": None,
                "license_days_left": None,
                "failover_total": None,
                "failover_delta": 0,
                "smtp_failed": None,
                "smtp_delta": 0,
            }
            cams_map: Dict[str, Dict[str, Any]] = {}

            def _ensure_cam(cid: str) -> Dict[str, Any]:
                if cid not in cams_map:
                    cams_map[cid] = {
                        "cam_id": cid,
                        "host": host_name,
                        "cam_name": "",
                        "cam_slug": "",
                        "name_source": "fallback",
                        "running": None,
                        "archive_hours": None,
                        "last_clock": 0,
                        "running_itemid": "",
                        "archive_itemid": "",
                    }
                return cams_map[cid]

            for it in items:
                if str(it.get("status")) != "0":
                    continue
                key = str(it.get("key_") or "")
                val_raw = it.get("lastvalue")
                clock = int(it.get("lastclock") or 0)
                val_num = _safe_float(val_raw)

                if key == "yucca.license.expired" and clock > 0 and val_num is not None:
                    raw_globals["license_expired"] = bool(int(val_num))
                elif key == "yucca.license.expires_at" and clock > 0 and val_num is not None:
                    exp_ts = int(val_num)
                    raw_globals["license_expires_at"] = exp_ts
                    if exp_ts > 0:
                        exp_dt = datetime.fromtimestamp(exp_ts, tz=timezone.utc)
                        raw_globals["license_expires_iso"] = exp_dt.isoformat(timespec="seconds")
                        raw_globals["license_days_left"] = round((exp_ts - now_ts) / 86400.0, 1)
                elif key == "yucca.failover.total" and clock > 0 and val_num is not None:
                    cur_f = int(val_num)
                    raw_globals["failover_total"] = cur_f
                    prev_f = prev_globals.get("failover_total")
                    raw_globals["failover_delta"] = max(0, cur_f - int(prev_f)) if prev_f is not None else 0
                elif key == "yucca.smtp.failed" and clock > 0 and val_num is not None:
                    cur_s = int(val_num)
                    raw_globals["smtp_failed"] = cur_s
                    prev_s = prev_globals.get("smtp_failed")
                    raw_globals["smtp_delta"] = max(0, cur_s - int(prev_s)) if prev_s is not None else 0
                else:
                    m_run = re.match(r"^yucca\.stream\.running\[([^\]]+)\]$", key)
                    m_arch = re.match(r"^yucca\.stream\.archive_depth\[([^\]]+)\]$", key)
                    if m_run:
                        cid = m_run.group(1).strip()
                        cam = _ensure_cam(cid)
                        cam["running_itemid"] = str(it.get("itemid") or "")
                        if clock > 0 and val_num is not None:
                            cam["running"] = 1 if int(val_num) == 1 else 0
                            cam["last_clock"] = max(cam["last_clock"], clock)
                        _apply_item_camera_name(cam, it)
                    elif m_arch:
                        cid = m_arch.group(1).strip()
                        cam = _ensure_cam(cid)
                        cam["archive_itemid"] = str(it.get("itemid") or "")
                        if clock > 0 and val_num is not None:
                            # Convert seconds -> hours only if units indicate seconds; otherwise treat as hours
                            units = str(it.get("units") or "").lower()
                            hrs = (val_num / 3600.0) if units in ("s", "sec", "uptime") or val_num > 10000 else val_num
                            cam["archive_hours"] = round(max(0.0, hrs), 1)
                            cam["last_clock"] = max(cam["last_clock"], clock)
                        _apply_item_camera_name(cam, it)

            stale_seconds = max(30, int(settings.get("yucca_stale_seconds") or 180))
            down_polls = max(1, int(settings.get("yucca_down_polls") or 2))
            burst_threshold = max(2, int(settings.get("yucca_burst_threshold") or 5))
            reminder_sec = max(60, int(settings.get("yucca_reminder_minutes") or 60) * 60)
            archive_low = float(settings.get("yucca_archive_low_hours") or 0.0)

            cams_out: List[Dict[str, Any]] = []
            new_down_candidates: List[Dict[str, Any]] = []
            new_stale_candidates: List[Dict[str, Any]] = []
            notifications: List[Tuple[str, str, Dict[str, Any], Optional[int]]] = []

            now_dt = datetime.now(timezone.utc)
            now_local_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            for cid, cam in cams_map.items():
                # Name resolution priority:
                # 1. Zabbix LLD/item metadata (already applied if present)
                # 2. SQLite directory
                # 3. JSON file directory
                # 4. Fallback cam-<id>
                if not cam["cam_name"]:
                    if cid in sqlite_dir and sqlite_dir[cid].get("name"):
                        cam["cam_name"] = sqlite_dir[cid]["name"]
                        cam["cam_slug"] = cam["cam_slug"] or sqlite_dir[cid].get("slug", "")
                        cam["name_source"] = "directory"
                    elif cid in file_dir and file_dir[cid].get("name"):
                        cam["cam_name"] = file_dir[cid]["name"]
                        cam["cam_slug"] = cam["cam_slug"] or file_dir[cid].get("slug", "")
                        cam["name_source"] = "json_file"
                    else:
                        cam["cam_name"] = f"cam-{cid}"
                        cam["name_source"] = "fallback"

                prev = prev_cams.get(cid) or {}
                prev_streak = int(prev.get("down_streak") or 0)
                last_clock = int(cam.get("last_clock") or 0)
                if cam.get("running") == 0:
                    cam["status"] = "OFFLINE"
                    cam["down_streak"] = prev_streak + 1
                elif cam.get("running") == 1:
                    cam["status"] = "ONLINE"
                    cam["down_streak"] = 0
                else:
                    cam["status"] = "STALE"
                    cam["down_streak"] = 0

                cams_out.append(cam)

                # ---------- Incident & Alert Evaluation ----------
                # 1) CAMERA_DOWN
                active_down = db.yucca_get_active_incident(host_name, cid, "CAMERA_DOWN")
                if cam["status"] == "OFFLINE" and cam["down_streak"] >= down_polls:
                    if not active_down:
                        inc = db.yucca_create_incident(
                            host=host_name,
                            cam_id=cid,
                            cam_name=cam["cam_name"],
                            cam_slug=cam["cam_slug"],
                            event_type="CAMERA_DOWN",
                            reason=f"running = 0 ({cam['down_streak']} опросов подряд)",
                            archive_hours=cam.get("archive_hours"),
                        )
                        new_down_candidates.append({"cam": cam, "incident": inc})
                    elif _should_remind(active_down.get("last_notified_at"), now_dt, reminder_sec):
                        msg = _fmt_cam_down(host_name, cam, now_local_str, reminder=True)
                        notifications.append(("ALERT", msg, cam, int(active_down["id"])))
                elif cam["status"] == "ONLINE" and active_down:
                    resolved = db.yucca_resolve_incident(int(active_down["id"]))
                    downtime_min = _duration_minutes(active_down.get("started_at"), now_dt)
                    msg = _fmt_cam_recovered(host_name, cam, downtime_min)
                    notifications.append(("RECOVERY", msg, cam, None))

                # 2) CAMERA_STALE
                active_stale = db.yucca_get_active_incident(host_name, cid, "CAMERA_STALE")
                if cam["status"] == "STALE":
                    if not active_stale:
                        inc = db.yucca_create_incident(
                            host=host_name,
                            cam_id=cid,
                            cam_name=cam["cam_name"],
                            cam_slug=cam["cam_slug"],
                            event_type="CAMERA_STALE",
                            reason=f"Нет свежих данных > {stale_seconds}s",
                            archive_hours=cam.get("archive_hours"),
                        )
                        new_stale_candidates.append({"cam": cam, "incident": inc})
                    elif _should_remind(active_stale.get("last_notified_at"), now_dt, reminder_sec):
                        new_stale_candidates.append({"cam": cam, "incident": active_stale})
                elif active_stale:
                    db.yucca_resolve_incident(int(active_stale["id"]))
                    downtime_min = _duration_minutes(active_stale.get("started_at"), now_dt)
                    msg = _fmt_cam_recovered(host_name, cam, downtime_min, label="Данные снова поступают")
                    notifications.append(("RECOVERY", msg, cam, None))

                # 3) ARCHIVE_LOW (optional)
                active_arch = db.yucca_get_active_incident(host_name, cid, "ARCHIVE_LOW")
                arch_h = cam.get("archive_hours")
                if archive_low > 0 and arch_h is not None and arch_h < archive_low:
                    if not active_arch:
                        inc = db.yucca_create_incident(
                            host=host_name,
                            cam_id=cid,
                            cam_name=cam["cam_name"],
                            cam_slug=cam["cam_slug"],
                            event_type="ARCHIVE_LOW",
                            reason=f"Архив {arch_h:.1f} ч < {archive_low:.1f} ч",
                            archive_hours=arch_h,
                        )
                        msg = _fmt_cam_archive_low(host_name, cam, archive_low, now_local_str)
                        notifications.append(("ALERT", msg, cam, int(inc["id"])))
                elif active_arch and (arch_h is None or arch_h >= archive_low or archive_low <= 0):
                    db.yucca_resolve_incident(int(active_arch["id"]))

            # Save snapshots & sync metadata
            db.yucca_save_cameras(cams_out)
            db.yucca_set_meta("globals", raw_globals)
            db.yucca_set_meta("sync_status", {
                "ok": True,
                "error": "",
                "checked_at": now_iso,
                "last_ok_at": now_iso,
                "hostid": hostid,
                "host": host_name,
                "cameras_count": len(cams_out),
            })

            # Handle burst aggregation for newly downed cameras
            if len(new_down_candidates) >= burst_threshold:
                burst_msg = _fmt_burst_down(host_name, [x["cam"] for x in new_down_candidates], now_local_str)
                ok = await self._send_tg(settings, burst_msg, "burst", "Массовое падение камер")
                if ok:
                    for x in new_down_candidates:
                        db.yucca_update_incident_notified(int(x["incident"]["id"]), now_iso)
            else:
                for x in new_down_candidates:
                    msg = _fmt_cam_down(host_name, x["cam"], now_local_str)
                    notifications.append(("ALERT", msg, x["cam"], int(x["incident"]["id"])))

            # Handle burst aggregation for STALE cameras (e.g. collector stopped)
            if len(new_stale_candidates) >= burst_threshold:
                stale_msg = _fmt_burst_stale(host_name, [x["cam"] for x in new_stale_candidates], stale_seconds, now_local_str)
                ok = await self._send_tg(settings, stale_msg, "burst_stale", "Массовый STALE камер")
                if ok:
                    for x in new_stale_candidates:
                        db.yucca_update_incident_notified(int(x["incident"]["id"]), now_iso)
            else:
                for x in new_stale_candidates:
                    msg = _fmt_cam_stale(host_name, x["cam"], stale_seconds, now_local_str)
                    notifications.append(("ALERT", msg, x["cam"], int(x["incident"]["id"])))

            # Dispatch queued individual alerts/recoveries
            for ev_type, text, cam, inc_id in notifications:
                ok = await self._send_tg(
                    settings,
                    text,
                    cam["cam_id"],
                    f"Yucca: {cam['cam_name']}",
                    event_type=ev_type,
                )
                if ok and inc_id is not None:
                    db.yucca_update_incident_notified(inc_id, now_iso)
                await asyncio.sleep(0.35)

            return self.get_status()

    async def fetch_camera_history(self, cam_id: str, hours: int = 24) -> Dict[str, Any]:
        settings = db.get_raw_settings()
        cam = db.yucca_get_camera(cam_id)
        if not cam:
            return {"cam_id": cam_id, "camera": None, "running": [], "archive": []}

        zbx_url = (settings.get("zabbix_url") or "").strip()
        zbx_token = (settings.get("zabbix_api_token") or "").strip()
        client = ZabbixClient(
            url=zbx_url,
            api_token=zbx_token,
            auth_mode=settings.get("zabbix_auth_mode", "bearer"),
            verify_ssl=bool(settings.get("verify_ssl", True)),
        )
        time_from = int(time.time()) - max(1, min(int(hours or 24), 168)) * 3600
        running_pts: List[Dict[str, Any]] = []
        archive_pts: List[Dict[str, Any]] = []

        if cam.get("running_itemid"):
            running_pts = await client._fetch_history_series(
                {"itemid": cam["running_itemid"], "value_type": 3},
                time_from,
                max_points=120,
            )
        if cam.get("archive_itemid"):
            archive_pts = await client._fetch_history_series(
                {"itemid": cam["archive_itemid"], "value_type": 0},
                time_from,
                max_points=120,
            )
        return {
            "cam_id": cam_id,
            "camera": cam,
            "hours": hours,
            "running": running_pts,
            "archive": archive_pts,
        }

    async def simulate_camera_event(self, cam_id: str, mode: str = "down") -> Dict[str, Any]:
        """Safe acceptance test helper: simulate CAMERA_DOWN or CAMERA_RECOVERED without modifying Zabbix."""
        settings = db.get_raw_settings()
        host_name = (settings.get("yucca_host") or "Dubr-Serv-Video").strip()
        cam = db.yucca_get_camera(cam_id)
        if not cam:
            cam = {
                "cam_id": str(cam_id),
                "host": host_name,
                "cam_name": f"cam-{cam_id}",
                "cam_slug": "",
                "archive_hours": None,
            }
        now_dt = datetime.now(timezone.utc)
        now_local_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        now_iso = db.utc_now_iso()

        if mode == "recover":
            active = db.yucca_get_active_incident(host_name, str(cam_id), "CAMERA_DOWN")
            downtime_min = _duration_minutes(active.get("started_at"), now_dt) if active else 0
            if active:
                db.yucca_resolve_incident(int(active["id"]))
            msg = _fmt_cam_recovered(host_name, cam, downtime_min)
            ok = await self._send_tg(settings, msg, str(cam_id), f"Yucca TEST: {cam['cam_name']}", event_type="RECOVERY")
            return {"ok": ok, "mode": "recover", "camera": cam["cam_name"], "incident_closed": bool(active)}
        else:
            inc = db.yucca_create_incident(
                host=host_name,
                cam_id=str(cam_id),
                cam_name=cam["cam_name"],
                cam_slug=cam.get("cam_slug") or "",
                event_type="CAMERA_DOWN",
                reason="Тестовая имитация running = 0",
                archive_hours=cam.get("archive_hours"),
            )
            msg = _fmt_cam_down(host_name, cam, now_local_str)
            ok = await self._send_tg(settings, msg, str(cam_id), f"Yucca TEST: {cam['cam_name']}", event_type="ALERT")
            if ok and inc:
                db.yucca_update_incident_notified(int(inc["id"]), now_iso)
            return {"ok": ok, "mode": "down", "camera": cam["cam_name"], "incident_id": inc.get("id")}

    async def _send_tg(
        self,
        settings: Dict[str, Any],
        text: str,
        cam_id: str,
        label: str,
        event_type: str = "ALERT",
    ) -> bool:
        tg_enabled = bool(settings.get("telegram_enabled", False))
        chat_id = str(settings.get("telegram_chat_id") or "").strip()
        thread_id = str(settings.get("telegram_thread_id") or "").strip() or None
        host_name = str(settings.get("yucca_host") or "Dubr-Serv-Video").strip()

        if not tg_enabled or not chat_id:
            db.add_alert_history(
                dedup_key=f"yucca:{host_name}:{cam_id}:{event_type}",
                event_type=event_type,
                hostid=host_name,
                host_name=host_name,
                host_ip="",
                metric_or_trigger=label,
                severity="critical" if event_type == "ALERT" else "info",
                value="OFFLINE" if event_type == "ALERT" else "ONLINE",
                threshold="running=1",
                message=text,
                delivery_status="disabled",
                error_message="Telegram выключен или не задан CHAT_ID",
                attempts=0,
            )
            return False

        client = TelegramClient(
            settings.get("telegram_bot_token", ""),
            proxy=settings.get("telegram_proxy") or None,
        )
        ok, err, attempts = await client.send_message(
            chat_id=chat_id,
            text=text,
            thread_id=thread_id,
        )
        db.add_alert_history(
            dedup_key=f"yucca:{host_name}:{cam_id}:{event_type}",
            event_type=event_type,
            hostid=host_name,
            host_name=host_name,
            host_ip="",
            metric_or_trigger=label,
            severity="critical" if event_type == "ALERT" else "info",
            value="OFFLINE" if event_type == "ALERT" else "ONLINE",
            threshold="running=1",
            message=text,
            delivery_status="sent" if ok else "failed",
            error_message=err,
            attempts=attempts,
        )
        return ok


def import_directory_payload(payload: Any) -> int:
    """Import camera names from LLD JSON, list of dicts, or id->{name,slug} map."""
    count = 0
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        # Raw Zabbix LLD format: {"data": [{"#CAM_ID": "1", "#CAM_NAME": "...", "#CAM_SLUG": "..."}]}
        items = payload["data"]
        for row in items:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("{#CAM_ID}") or row.get("#CAM_ID") or row.get("id") or "").strip()
            name = str(row.get("{#CAM_NAME}") or row.get("#CAM_NAME") or row.get("name") or "").strip()
            slug = str(row.get("{#CAM_SLUG}") or row.get("#CAM_SLUG") or row.get("slug") or "").strip()
            if cid and name:
                db.yucca_upsert_directory_entry(cid, name, slug)
                count += 1
        return count

    if isinstance(payload, list):
        for row in payload:
            if not isinstance(row, dict):
                continue
            cid = str(row.get("id") or row.get("cam_id") or row.get("{#CAM_ID}") or "").strip()
            name = str(row.get("name") or row.get("cam_name") or row.get("{#CAM_NAME}") or "").strip()
            slug = str(row.get("slug") or row.get("cam_slug") or row.get("{#CAM_SLUG}") or "").strip()
            if cid and name:
                db.yucca_upsert_directory_entry(cid, name, slug)
                count += 1
        return count

    if isinstance(payload, dict):
        for cid_k, val in payload.items():
            cid = str(cid_k).strip()
            if isinstance(val, str) and val.strip():
                db.yucca_upsert_directory_entry(cid, val.strip(), "")
                count += 1
            elif isinstance(val, dict):
                name = str(val.get("name") or val.get("cam_name") or "").strip()
                slug = str(val.get("slug") or val.get("cam_slug") or "").strip()
                if cid and name:
                    db.yucca_upsert_directory_entry(cid, name, slug)
                    count += 1
    return count


def _load_json_directory(path_str: str) -> Dict[str, Dict[str, str]]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.exists() or not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    out: Dict[str, Dict[str, str]] = {}
    if isinstance(raw, dict) and isinstance(raw.get("data"), list):
        for row in raw["data"]:
            if isinstance(row, dict):
                cid = str(row.get("{#CAM_ID}") or row.get("#CAM_ID") or row.get("id") or "").strip()
                name = str(row.get("{#CAM_NAME}") or row.get("#CAM_NAME") or row.get("name") or "").strip()
                slug = str(row.get("{#CAM_SLUG}") or row.get("#CAM_SLUG") or row.get("slug") or "").strip()
                if cid and name:
                    out[cid] = {"name": name, "slug": slug}
    elif isinstance(raw, dict):
        for cid, val in raw.items():
            if isinstance(val, dict) and val.get("name"):
                out[str(cid)] = {"name": str(val["name"]), "slug": str(val.get("slug") or "")}
            elif isinstance(val, str):
                out[str(cid)] = {"name": val, "slug": ""}
    elif isinstance(raw, list):
        for row in raw:
            if isinstance(row, dict):
                cid = str(row.get("id") or row.get("cam_id") or "").strip()
                name = str(row.get("name") or row.get("cam_name") or "").strip()
                slug = str(row.get("slug") or row.get("cam_slug") or "").strip()
                if cid and name:
                    out[cid] = {"name": name, "slug": slug}
    return out


def _apply_item_camera_name(cam: Dict[str, Any], item: Dict[str, Any]) -> None:
    """Priority 1: extract camera name & slug from Zabbix LLD tags or item name."""
    for tag in (item.get("tags") or []):
        tname = str(tag.get("tag") or "").lower()
        tval = str(tag.get("value") or "").strip()
        if not tval:
            continue
        if tname in ("cam_name", "camera_name", "name") and not cam["cam_name"]:
            cam["cam_name"] = _fix_mojibake(tval)
            cam["name_source"] = "lld"
        elif tname in ("cam_slug", "camera_slug", "slug") and not cam["cam_slug"]:
            cam["cam_slug"] = tval

    if not cam["cam_name"]:
        iname = str(item.get("name") or "").strip()
        if iname and not iname.startswith("yucca.stream.") and "{#" not in iname:
            # Handle prototype "Camera {#CAM_NAME} running [{#CAM_ID}]"
            m_proto = re.match(r"^Camera\s+(.+?)\s+(?:running|archive_depth)\s*\[", iname, flags=re.I)
            if m_proto:
                cam["cam_name"] = _fix_mojibake(m_proto.group(1).strip())
                cam["name_source"] = "lld"
            else:
                cleaned = re.sub(r"\s*[:\-]\s*(running|archive.*|status).*$", "", iname, flags=re.I).strip()
                if cleaned:
                    cam["cam_name"] = _fix_mojibake(cleaned)
                    cam["name_source"] = "lld"


def _fmt_cam_down(host: str, cam: Dict[str, Any], ts_str: str, reminder: bool = False) -> str:
    e = html.escape
    slug_part = f", slug: <code>{e(cam['cam_slug'])}</code>" if cam.get("cam_slug") else ""
    arch_part = f"{cam['archive_hours']:.1f} ч" if cam.get("archive_hours") is not None else "—"
    prefix = "🔁 Напоминание: " if reminder else ""
    return "\n".join([
        f"🔴 <b>{prefix}Камера не работает — {e(host)}</b>",
        f"Камера: <b>{e(cam['cam_name'])}</b> (ID: <code>{e(cam['cam_id'])}</code>{slug_part})",
        f"Статус: running = 0 | Архив: {arch_part}",
        f"Время: {ts_str}",
    ])


def _fmt_cam_recovered(host: str, cam: Dict[str, Any], downtime_min: int, label: str = "Камера восстановлена") -> str:
    e = html.escape
    return "\n".join([
        f"🟢 <b>{e(label)} — {e(host)}</b>",
        f"Камера: <b>{e(cam['cam_name'])}</b> (ID: <code>{e(cam['cam_id'])}</code>)",
        f"Простой: {downtime_min} мин",
    ])


def _fmt_cam_stale(host: str, cam: Dict[str, Any], stale_seconds: int, ts_str: str) -> str:
    e = html.escape
    return "\n".join([
        f"🟠 <b>Нет свежих данных с камеры (STALE) — {e(host)}</b>",
        f"Камера: <b>{e(cam['cam_name'])}</b> (ID: <code>{e(cam['cam_id'])}</code>)",
        f"Статус: нет обновлений &gt; {stale_seconds} сек",
        f"Время: {ts_str}",
    ])


def _fmt_cam_archive_low(host: str, cam: Dict[str, Any], threshold_h: float, ts_str: str) -> str:
    e = html.escape
    return "\n".join([
        f"🟡 <b>Низкая глубина архива — {e(host)}</b>",
        f"Камера: <b>{e(cam['cam_name'])}</b> (ID: <code>{e(cam['cam_id'])}</code>)",
        f"Архив: <code>{cam['archive_hours']:.1f} ч</code> (порог: <code>{threshold_h:.1f} ч</code>)",
        f"Время: {ts_str}",
    ])


def _fmt_burst_stale(host: str, cams: List[Dict[str, Any]], stale_seconds: int, ts_str: str) -> str:
    e = html.escape
    return "\n".join([
        f"🟠 <b>Нет свежих данных с камер ({len(cams)} шт., STALE) — {e(host)}</b>",
        f"Причина: данные не обновлялись &gt; {stale_seconds} сек (проверьте сборщик <code>yucca-to-zabbix.py</code>)",
        f"Время: {ts_str}",
    ])


def _fmt_burst_down(host: str, cams: List[Dict[str, Any]], ts_str: str) -> str:
    e = html.escape
    lines = [
        f"🚨 <b>Массовое падение камер ({len(cams)} шт.) — {e(host)}</b>",
        f"Время: {ts_str}",
        "",
    ]
    for c in cams[:25]:
        slug_p = f" / {e(c['cam_slug'])}" if c.get("cam_slug") else ""
        lines.append(f"• <b>{e(c['cam_name'])}</b> (ID: <code>{e(c['cam_id'])}</code>{slug_p})")
    if len(cams) > 25:
        lines.append(f"… и ещё {len(cams) - 25} камер")
    return "\n".join(lines)


def _should_remind(last_notified_at: Optional[str], now_dt: datetime, reminder_sec: int) -> bool:
    if not last_notified_at:
        return True
    try:
        prev_dt = datetime.fromisoformat(last_notified_at)
        if prev_dt.tzinfo is None:
            prev_dt = prev_dt.replace(tzinfo=timezone.utc)
        return (now_dt - prev_dt).total_seconds() >= reminder_sec
    except ValueError:
        return True


def _duration_minutes(started_at: Optional[str], now_dt: datetime) -> int:
    if not started_at:
        return 0
    try:
        st_dt = datetime.fromisoformat(started_at)
        if st_dt.tzinfo is None:
            st_dt = st_dt.replace(tzinfo=timezone.utc)
        return max(0, int((now_dt - st_dt).total_seconds() // 60))
    except ValueError:
        return 0


def _cam_sort_key(cid: str) -> Tuple[int, str]:
    try:
        return (0, f"{int(cid):08d}")
    except ValueError:
        return (1, str(cid))


def _fix_mojibake(text: str) -> str:
    """Repair UTF-8 bytes mis-decoded as Latin-1 (e.g. 'Ð\\xa0ÐµÑ\\x81...' -> 'Рес...')."""
    if not text:
        return text
    try:
        fixed = text.encode("latin1").decode("utf-8")
        if any("\u0400" <= ch <= "\u04ff" for ch in fixed):
            return fixed
    except (UnicodeEncodeError, UnicodeDecodeError):
        pass
    return text


def _safe_float(val: Any) -> Optional[float]:
    try:
        if val is None or val == "":
            return None
        return float(val)
    except (TypeError, ValueError):
        return None
