import base64
import html
import logging
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import config, db
from app.alert_engine import AlertEngine
from app.site_monitor import SiteMonitor
from app.telegram_client import TelegramClient, TelegramError
from app.yucca_monitor import YuccaMonitor, import_directory_payload
from app.zabbix_client import (
    ZabbixClient,
    ZabbixError,
    _fetch_docker_container_details_impl,
    _fetch_docker_containers_impl,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
# Prevent httpx from logging full URLs containing Telegram Bot Token
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

engine = AlertEngine()
yucca = YuccaMonitor()
site_monitor = SiteMonitor()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init_db()
    engine.start()
    yucca.start()
    site_monitor.start()
    try:
        yield
    finally:
        await site_monitor.stop()
        await yucca.stop()
        await engine.stop()


app = FastAPI(
    title="Zabbix Dashboard & Telegram Alerts",
    version="1.0.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def optional_basic_auth(request: Request, call_next):
    if config.AUTH_ENABLED and request.url.path not in ("/api/health", "/t.js", "/api/t"):
        auth_header = request.headers.get("Authorization", "")
        authorized = False
        if auth_header.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth_header[6:]).decode("utf-8")
                username, _, password = decoded.partition(":")
                authorized = config.verify_basic_auth(username, password)
            except Exception:
                authorized = False
        if not authorized:
            return JSONResponse(
                status_code=401,
                content={"detail": "Требуется авторизация"},
                headers={"WWW-Authenticate": 'Basic realm="Zabbix Dashboard"'},
            )
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# ---------- Pydantic Models ----------

class TestZabbixPayload(BaseModel):
    zabbix_url: Optional[str] = None
    zabbix_api_token: Optional[str] = None
    zabbix_auth_mode: Optional[str] = None
    zabbix_host_group: Optional[str] = None
    verify_ssl: Optional[bool] = None


class TestTelegramPayload(BaseModel):
    telegram_bot_token: Optional[str] = None
    telegram_chat_id: Optional[str] = None
    telegram_thread_id: Optional[str] = None
    telegram_proxy: Optional[str] = None
    message: Optional[str] = None


class MutePayload(BaseModel):
    scope: str = Field(default="all", description="'all' or 'host'")
    hostid: Optional[str] = None
    host_name: Optional[str] = ""
    duration_hours: Optional[float] = Field(
        default=1.0,
        description="1, 4, 24, or null/0 for until lifted",
    )
    reason: Optional[str] = ""


# ---------- Health & Dashboard ----------

@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "engine_status": engine.last_poll_status,
        "auth_enabled": config.AUTH_ENABLED,
    }


@app.get("/api/dashboard")
async def get_dashboard(refresh: bool = Query(default=False)):
    return await engine.get_dashboard_data(force_refresh=refresh)


@app.get("/api/hosts/{hostid}/details")
async def get_host_details(hostid: str, hours: int = Query(default=24, ge=1, le=168)):
    settings = db.get_raw_settings()
    zbx_url = (settings.get("zabbix_url") or "").strip()
    zbx_token = (settings.get("zabbix_api_token") or "").strip()
    if not zbx_url or not zbx_token:
        raise HTTPException(status_code=400, detail="Zabbix не настроен")

    client = ZabbixClient(
        url=zbx_url,
        api_token=zbx_token,
        auth_mode=settings.get("zabbix_auth_mode", "bearer"),
        verify_ssl=bool(settings.get("verify_ssl", True)),
    )
    try:
        details = await client.fetch_host_details(hostid=hostid, hours=hours)
        details["override"] = db.get_host_override(hostid)
        details["muted"] = db.is_muted(hostid) is not None
        yucca_host = str(settings.get("yucca_host") or "Dubr-Serv-Video").strip().lower()
        if settings.get("yucca_enabled", True) and (
            details.get("host", "").lower() == yucca_host
            or details.get("name", "").lower() == yucca_host
        ):
            details["yucca"] = yucca.get_status()
        return details
    except ZabbixError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- Settings ----------

@app.get("/api/settings")
async def get_settings():
    return db.get_public_settings()


@app.put("/api/settings")
async def put_settings(payload: Dict[str, Any] = Body(...)):
    updated = db.update_settings(payload)
    return {"ok": True, "settings": updated}


@app.post("/api/settings/test-zabbix")
async def test_zabbix(payload: Optional[TestZabbixPayload] = Body(default=None)):
    stored = db.get_raw_settings()
    p = payload or TestZabbixPayload()

    url = (p.zabbix_url if p.zabbix_url is not None else stored.get("zabbix_url", "")).strip()
    raw_token = p.zabbix_api_token
    if raw_token is None or config.is_masked_or_empty(raw_token):
        token = stored.get("zabbix_api_token", "")
    else:
        token = raw_token.strip()
    auth_mode = p.zabbix_auth_mode or stored.get("zabbix_auth_mode", "bearer")
    host_group = p.zabbix_host_group if p.zabbix_host_group is not None else stored.get("zabbix_host_group", "")
    verify_ssl = p.verify_ssl if p.verify_ssl is not None else bool(stored.get("verify_ssl", True))

    if not url:
        raise HTTPException(status_code=400, detail="Укажите URL Zabbix")
    if not token:
        raise HTTPException(status_code=400, detail="Укажите Zabbix API Token")

    client = ZabbixClient(url=url, api_token=token, auth_mode=auth_mode, verify_ssl=verify_ssl)
    try:
        result = await client.test_connection(host_group=host_group)
        return result
    except ZabbixError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/settings/test-telegram")
async def test_telegram(payload: Optional[TestTelegramPayload] = Body(default=None)):
    stored = db.get_raw_settings()
    p = payload or TestTelegramPayload()

    raw_token = p.telegram_bot_token
    if raw_token is None or config.is_masked_or_empty(raw_token):
        token = stored.get("telegram_bot_token", "")
    else:
        token = raw_token.strip()

    chat_id = (p.telegram_chat_id if p.telegram_chat_id is not None else stored.get("telegram_chat_id", "")).strip()
    thread_id = (p.telegram_thread_id if p.telegram_thread_id is not None else stored.get("telegram_thread_id", "")).strip() or None
    proxy = (p.telegram_proxy if p.telegram_proxy is not None else stored.get("telegram_proxy", "")).strip() or None

    if not token:
        raise HTTPException(status_code=400, detail="Укажите Telegram Bot Token")
    if not chat_id:
        raise HTTPException(status_code=400, detail="Укажите Telegram Chat ID")

    custom_msg = (p.message or "").strip()
    text = custom_msg if custom_msg else (
        "🔔 <b>Тестовое сообщение Zabbix Dashboard</b>\n"
        f"Подключение к Telegram работает корректно.\n"
        f"Время: <code>{html.escape(datetime.now().strftime('%Y-%m-%d %H:%M:%S'))}</code>"
    )
    client = TelegramClient(bot_token=token, proxy=proxy)
    ok, err, attempts = await client.send_message(chat_id=chat_id, text=text, thread_id=thread_id, max_retries=2)
    db.add_alert_history(
        dedup_key="test:telegram:info",
        event_type="TEST",
        hostid="0",
        host_name="Система",
        host_ip="",
        metric_or_trigger="Тест отправки Telegram",
        severity="info",
        value="TEST",
        threshold="-",
        message=text,
        delivery_status="sent" if ok else "failed",
        error_message=err,
        attempts=attempts,
    )
    if not ok:
        raise HTTPException(status_code=400, detail=err or "Не удалось отправить сообщение")
    return {"ok": True, "attempts": attempts}


@app.post("/api/settings/telegram-info")
async def telegram_info(payload: Optional[TestTelegramPayload] = Body(default=None)):
    stored = db.get_raw_settings()
    p = payload or TestTelegramPayload()
    raw_token = p.telegram_bot_token
    if raw_token is None or config.is_masked_or_empty(raw_token):
        token = stored.get("telegram_bot_token", "")
    else:
        token = raw_token.strip()

    if not token:
        raise HTTPException(status_code=400, detail="Укажите Telegram Bot Token")

    proxy = (p.telegram_proxy if p.telegram_proxy is not None else stored.get("telegram_proxy", "")).strip() or None
    client = TelegramClient(bot_token=token, proxy=proxy)
    try:
        me = await client.get_me()
        chats = await client.get_recent_chats()
        return {"ok": True, "bot": me, "chats": chats}
    except TelegramError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/settings/export")
async def export_settings(include_secrets: bool = Query(default=False)):
    return db.export_config(include_secrets=include_secrets)


@app.post("/api/settings/import")
async def import_settings(payload: Dict[str, Any] = Body(...)):
    res = db.import_config(payload)
    return {"ok": True, **res}


# ---------- Host Alert Overrides ----------

@app.get("/api/alerts/overrides")
async def list_overrides():
    return {"overrides": db.list_host_overrides()}


@app.get("/api/hosts/{hostid}/alert-override")
async def get_host_override(hostid: str):
    ov = db.get_host_override(hostid)
    if not ov:
        return {
            "hostid": hostid,
            "exists": False,
            "alerts_disabled": False,
            "cpu_warn": None,
            "cpu_crit": None,
            "ram_warn": None,
            "ram_crit": None,
            "disk_warn": None,
            "disk_crit": None,
            "host_down_enabled": None,
            "trigger_min_severity": None,
            "note": "",
        }
    return {**ov, "exists": True}


@app.put("/api/hosts/{hostid}/alert-override")
async def put_host_override(hostid: str, payload: Dict[str, Any] = Body(...)):
    saved = db.upsert_host_override(hostid, payload)
    return {"ok": True, "override": saved}


@app.delete("/api/hosts/{hostid}/alert-override")
async def delete_host_override(hostid: str):
    deleted = db.delete_host_override(hostid)
    return {"ok": deleted}


# ---------- Alert Rules (Custom) ----------

@app.get("/api/alerts/rules")
async def list_rules():
    return {"rules": db.list_custom_rules()}


@app.post("/api/alerts/rules")
async def create_rule(payload: Dict[str, Any] = Body(...)):
    try:
        rule = db.create_custom_rule(payload)
        return {"ok": True, "rule": rule}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.put("/api/alerts/rules/{rule_id}")
async def update_rule(rule_id: int, payload: Dict[str, Any] = Body(...)):
    try:
        rule = db.update_custom_rule(rule_id, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not rule:
        raise HTTPException(status_code=404, detail="Правило не найдено")
    return {"ok": True, "rule": rule}


@app.delete("/api/alerts/rules/{rule_id}")
async def delete_rule(rule_id: int):
    deleted = db.delete_custom_rule(rule_id)
    return {"ok": deleted}


# ---------- Alert History & Mutes ----------

@app.get("/api/alerts/history")
async def get_history(limit: int = Query(default=100, ge=1, le=1000)):
    return {"items": db.get_alert_history(limit=limit)}


@app.get("/api/alerts/mutes")
async def get_mutes():
    return {"mutes": db.list_active_mutes()}


@app.post("/api/alerts/mute")
async def create_mute(payload: MutePayload):
    scope = payload.scope.strip().lower()
    if scope not in ("all", "host"):
        raise HTTPException(status_code=400, detail="scope должен быть 'all' или 'host'")
    if scope == "host" and not payload.hostid:
        raise HTTPException(status_code=400, detail="Для scope='host' укажите hostid")

    muted_until: Optional[str] = None
    if payload.duration_hours and payload.duration_hours > 0:
        until_dt = datetime.now(timezone.utc) + timedelta(hours=float(payload.duration_hours))
        muted_until = until_dt.isoformat(timespec="seconds")

    mute = db.add_mute(
        scope=scope,
        hostid=payload.hostid,
        host_name=payload.host_name or "",
        reason=payload.reason or "",
        muted_until=muted_until,
    )
    return {"ok": True, "mute": mute}


@app.delete("/api/alerts/mute/{mute_id}")
async def remove_mute(mute_id: int):
    deleted = db.delete_mute(mute_id)
    return {"ok": deleted}


# ---------- Docker Containers ----------

_docker_cache: Dict[str, Any] = {"ts": 0.0, "data": None}


@app.get("/api/docker/containers")
async def get_docker_containers(refresh: bool = Query(default=False)):
    import time as _time
    settings = db.get_raw_settings()
    zbx_url = (settings.get("zabbix_url") or "").strip()
    zbx_token = (settings.get("zabbix_api_token") or "").strip()
    if not zbx_url or not zbx_token:
        raise HTTPException(status_code=400, detail="Zabbix не настроен")
    ttl = max(5, int(settings.get("cache_ttl_seconds") or 30))
    now = _time.monotonic()
    if not refresh and _docker_cache["data"] is not None and (now - _docker_cache["ts"]) < ttl:
        return _docker_cache["data"]
    client = ZabbixClient(
        url=zbx_url,
        api_token=zbx_token,
        auth_mode=settings.get("zabbix_auth_mode", "bearer"),
        verify_ssl=bool(settings.get("verify_ssl", True)),
    )
    try:
        data = await _fetch_docker_containers_impl(client)
        _docker_cache["ts"] = now
        _docker_cache["data"] = data
        return data
    except ZabbixError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/docker/containers/{hostid}/{container_name}/details")
async def get_docker_container_details(
    hostid: str,
    container_name: str,
    hours: int = Query(default=24, ge=1, le=168),
):
    settings = db.get_raw_settings()
    zbx_url = (settings.get("zabbix_url") or "").strip()
    zbx_token = (settings.get("zabbix_api_token") or "").strip()
    if not zbx_url or not zbx_token:
        raise HTTPException(status_code=400, detail="Zabbix не настроен")
    client = ZabbixClient(
        url=zbx_url,
        api_token=zbx_token,
        auth_mode=settings.get("zabbix_auth_mode", "bearer"),
        verify_ssl=bool(settings.get("verify_ssl", True)),
    )
    try:
        return await _fetch_docker_container_details_impl(client, hostid, container_name, hours=hours)
    except ZabbixError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------- Websites / HTTP Monitoring ----------

@app.get("/api/sites")
async def list_sites():
    sites = db.list_sites()
    total = len(sites)
    up = sum(1 for s in sites if s.get("last_status") == "up")
    down = sum(1 for s in sites if s.get("last_status") == "down")
    ssl_warn = sum(
        1 for s in sites
        if s.get("last_ssl_days") is not None and s["last_ssl_days"] <= int(s.get("ssl_warn_days") or 14)
    )
    return {
        "summary": {"total": total, "up": up, "down": down, "ssl_warn": ssl_warn},
        "sites": sites,
    }


@app.post("/api/sites")
async def create_site(payload: Dict[str, Any] = Body(...)):
    name = str(payload.get("name") or "").strip()
    url = str(payload.get("url") or "").strip()
    if not name or not url:
        raise HTTPException(status_code=400, detail="Укажите название и URL сайта")
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
        payload = {**payload, "url": url}
    site = db.create_site(payload)
    if site.get("enabled"):
        checked = await site_monitor.check_site(int(site["id"]), send_alerts=False)
        if checked:
            site = checked
    return {"ok": True, "site": site}


@app.put("/api/sites/{site_id}")
async def update_site(site_id: int, payload: Dict[str, Any] = Body(...)):
    if "url" in payload:
        u = str(payload.get("url") or "").strip()
        if u and not u.startswith(("http://", "https://")):
            payload = {**payload, "url": f"https://{u}"}
    site = db.update_site(site_id, payload)
    if not site:
        raise HTTPException(status_code=404, detail="Сайт не найден")
    return {"ok": True, "site": site}


@app.delete("/api/sites/{site_id}")
async def delete_site(site_id: int):
    ok = db.delete_site(site_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Сайт не найден")
    return {"ok": True}


@app.post("/api/sites/{site_id}/check")
async def check_site_now(site_id: int):
    site = await site_monitor.check_site(site_id, send_alerts=False)
    if not site:
        raise HTTPException(status_code=404, detail="Сайт не найден")
    return {"ok": True, "site": site}


@app.post("/api/sites/check-all")
async def check_all_sites_now():
    sites = db.list_sites()
    for s in sites:
        if s.get("enabled"):
            await site_monitor.check_site(int(s["id"]), send_alerts=False)
    return await list_sites()


@app.get("/api/sites/{site_id}/history")
async def get_site_history(site_id: int, hours: int = Query(default=24, ge=1, le=168)):
    site = db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Сайт не найден")
    rows = db.get_site_history(site_id, hours=hours)
    points = [
        {"t": r["checked_at"], "v": round(float(r["latency_ms"]), 1)}
        for r in rows if r.get("latency_ms") is not None
    ]
    ok_cnt = sum(1 for r in rows if r.get("ok"))
    uptime_pct = round((ok_cnt / len(rows)) * 100.0, 2) if rows else None
    return {"site": site, "points": points, "checks": len(rows), "uptime_pct": uptime_pct, "hours": hours}


@app.get("/api/sites/{site_id}/analytics")
async def get_site_analytics(site_id: int, days: int = Query(default=7, ge=1, le=30)):
    site = db.get_site(site_id)
    if not site:
        raise HTTPException(status_code=404, detail="Сайт не найден")
    return db.get_site_analytics(site_id, days=days)


_TRACKER_JS = """(function(){
  try {
    var s = document.currentScript || document.querySelector('script[data-site]');
    if (!s) return;
    var id = s.getAttribute('data-site');
    if (!id) return;
    var base = new URL(s.src).origin;
    var payload = JSON.stringify({
      s: Number(id),
      p: location.pathname || '/',
      r: document.referrer || ''
    });
    if (window.fetch) {
      fetch(base + '/api/t', {
        method: 'POST',
        body: payload,
        mode: 'cors',
        credentials: 'omit',
        keepalive: true
      }).catch(function(){});
    } else if (navigator.sendBeacon) {
      navigator.sendBeacon(base + '/api/t', payload);
    }
  } catch(e) {}
})();
"""


def _cors_headers(request: Request) -> Dict[str, str]:
    origin = request.headers.get("origin") or ""
    if origin:
        return {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
            "Vary": "Origin",
        }
    return {"Access-Control-Allow-Origin": "*"}


@app.get("/t.js")
async def tracker_script():
    return Response(
        content=_TRACKER_JS,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "Access-Control-Allow-Origin": "*",
        },
    )


@app.options("/api/t")
async def tracker_options(request: Request):
    headers = _cors_headers(request)
    headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    headers["Access-Control-Allow-Headers"] = "Content-Type"
    headers["Access-Control-Max-Age"] = "86400"
    return Response(status_code=204, headers=headers)


@app.post("/api/t")
async def tracker_collect(request: Request):
    import hashlib
    import json as _json
    import time as _time
    from urllib.parse import urlparse as _urlparse

    cors = _cors_headers(request)
    try:
        raw_body = await request.body()
        data = _json.loads(raw_body.decode("utf-8"))
    except Exception:
        return Response(status_code=204, headers=cors)

    try:
        site_id = int(data.get("s") or 0)
    except (TypeError, ValueError):
        return Response(status_code=204, headers=cors)
    if site_id <= 0 or not db.get_site(site_id):
        return Response(status_code=204, headers=cors)

    path = str(data.get("p") or "/").strip() or "/"
    raw_ref = str(data.get("r") or "").strip()
    ref_host = ""
    if raw_ref:
        try:
            ref_host = (_urlparse(raw_ref).hostname or "").lower()
        except Exception:
            ref_host = ""

    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    ip = xff or (request.client.host if request.client else "")
    ua = (request.headers.get("user-agent") or "").lower()
    device = "mobile" if any(k in ua for k in ("mobile", "android", "iphone", "ipad")) else "desktop"

    now_ts = int(_time.time())
    day = datetime.now().strftime("%Y-%m-%d")
    visitor_hash = hashlib.sha256(f"{ip}|{ua}|{day}|{site_id}".encode("utf-8")).hexdigest()[:20]

    db.record_site_pageview(
        site_id,
        ts=now_ts,
        day=day,
        visitor_hash=visitor_hash,
        path=path,
        referrer=ref_host,
        device=device,
    )
    return Response(status_code=204, headers=cors)


# ---------- Yucca Video Monitoring ----------

@app.get("/api/yucca/status")
async def yucca_status():
    return yucca.get_status()


@app.post("/api/yucca/refresh")
async def yucca_refresh():
    return await yucca.poll_once()


@app.get("/api/yucca/cameras/{cam_id}/history")
async def yucca_camera_history(cam_id: str, hours: int = Query(default=24, ge=1, le=168)):
    return await yucca.fetch_camera_history(cam_id=cam_id, hours=hours)


@app.post("/api/yucca/incidents/{incident_id}/ack")
async def yucca_ack_incident(incident_id: int):
    inc = db.yucca_ack_incident(incident_id)
    if not inc:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    return {"ok": True, "incident": inc}


@app.post("/api/yucca/directory/import")
async def yucca_import_directory(payload: Any = Body(...)):
    count = import_directory_payload(payload)
    return {"ok": True, "imported": count}


@app.put("/api/yucca/directory/{cam_id}")
async def yucca_update_camera_name(cam_id: str, payload: Dict[str, Any] = Body(...)):
    name = str(payload.get("name") or payload.get("cam_name") or "").strip()
    slug = str(payload.get("slug") or payload.get("cam_slug") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Укажите имя камеры")
    db.yucca_upsert_directory_entry(cam_id, name, slug)
    return {"ok": True, "cam_id": cam_id, "name": name, "slug": slug}


@app.post("/api/yucca/simulate")
async def yucca_simulate(payload: Dict[str, Any] = Body(...)):
    cam_id = str(payload.get("cam_id") or "1").strip()
    mode = str(payload.get("mode") or "down").strip().lower()
    if mode not in ("down", "recover"):
        raise HTTPException(status_code=400, detail="mode должен быть 'down' или 'recover'")
    return await yucca.simulate_camera_event(cam_id=cam_id, mode=mode)


# ---------- Static Frontend ----------

if config.STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(config.STATIC_DIR)), name="static")


@app.get("/")
async def index():
    index_file = config.STATIC_DIR / "index.html"
    if not index_file.exists():
        return {"message": "Static UI not found"}
    return FileResponse(str(index_file))
