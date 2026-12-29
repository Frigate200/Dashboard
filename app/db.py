import json
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from app.config import DB_PATH, DATA_DIR, get_env_defaults, is_masked_or_empty, mask_secret

_lock = threading.RLock()

SECRET_KEYS = {"zabbix_api_token", "telegram_bot_token"}

ALLOWED_SETTING_KEYS = set(get_env_defaults().keys())


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_connection() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db() -> None:
    """Initialize SQLite schema and seed default settings from environment."""
    with _lock:
        conn = get_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS host_overrides (
                    hostid TEXT PRIMARY KEY,
                    host_name TEXT DEFAULT '',
                    alerts_disabled INTEGER NOT NULL DEFAULT 0,
                    cpu_warn REAL,
                    cpu_crit REAL,
                    ram_warn REAL,
                    ram_crit REAL,
                    disk_warn REAL,
                    disk_crit REAL,
                    host_down_enabled INTEGER,
                    trigger_min_severity INTEGER,
                    note TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alert_states (
                    dedup_key TEXT PRIMARY KEY,
                    hostid TEXT NOT NULL,
                    host_name TEXT DEFAULT '',
                    metric_or_trigger TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL,
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    last_notified_at TEXT,
                    last_value TEXT DEFAULT '',
                    threshold TEXT DEFAULT '',
                    firing_notified INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS alert_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    dedup_key TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    hostid TEXT NOT NULL,
                    host_name TEXT DEFAULT '',
                    host_ip TEXT DEFAULT '',
                    metric_or_trigger TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    value TEXT DEFAULT '',
                    threshold TEXT DEFAULT '',
                    message TEXT DEFAULT '',
                    delivery_status TEXT NOT NULL,
                    error_message TEXT DEFAULT '',
                    attempts INTEGER NOT NULL DEFAULT 1
                );

                CREATE TABLE IF NOT EXISTS alert_mutes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    hostid TEXT,
                    host_name TEXT DEFAULT '',
                    reason TEXT DEFAULT '',
                    muted_until TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS custom_alert_rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    hostid TEXT DEFAULT '',
                    host_name TEXT DEFAULT '',
                    metric TEXT NOT NULL,
                    mount_point TEXT DEFAULT '',
                    operator TEXT NOT NULL,
                    threshold REAL NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'warning',
                    message_template TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS yucca_cameras (
                    cam_id TEXT PRIMARY KEY,
                    host TEXT NOT NULL DEFAULT 'Dubr-Serv-Video',
                    cam_name TEXT NOT NULL DEFAULT '',
                    cam_slug TEXT NOT NULL DEFAULT '',
                    name_source TEXT NOT NULL DEFAULT 'fallback',
                    running INTEGER,
                    archive_hours REAL,
                    last_clock INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'STALE',
                    down_streak INTEGER NOT NULL DEFAULT 0,
                    running_itemid TEXT DEFAULT '',
                    archive_itemid TEXT DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS yucca_directory (
                    cam_id TEXT PRIMARY KEY,
                    cam_name TEXT NOT NULL DEFAULT '',
                    cam_slug TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS yucca_incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    host TEXT NOT NULL,
                    cam_id TEXT NOT NULL,
                    cam_name TEXT NOT NULL DEFAULT '',
                    cam_slug TEXT NOT NULL DEFAULT '',
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    reason TEXT NOT NULL DEFAULT '',
                    archive_hours REAL,
                    started_at TEXT NOT NULL,
                    resolved_at TEXT,
                    acked_at TEXT,
                    last_notified_at TEXT
                );

                CREATE TABLE IF NOT EXISTS yucca_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_yucca_incidents_status
                    ON yucca_incidents (status, id DESC);
                CREATE INDEX IF NOT EXISTS idx_yucca_incidents_key
                    ON yucca_incidents (host, cam_id, event_type, status);

                CREATE INDEX IF NOT EXISTS idx_alert_history_created_at
                    ON alert_history (created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_alert_mutes_scope_host
                    ON alert_mutes (scope, hostid);

                CREATE TABLE IF NOT EXISTS sites (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL,
                    enabled INTEGER NOT NULL DEFAULT 1,
                    expected_status INTEGER NOT NULL DEFAULT 200,
                    timeout_sec INTEGER NOT NULL DEFAULT 10,
                    verify_ssl INTEGER NOT NULL DEFAULT 1,
                    ssl_warn_days INTEGER NOT NULL DEFAULT 14,
                    check_interval_sec INTEGER NOT NULL DEFAULT 60,
                    last_status TEXT NOT NULL DEFAULT 'unknown',
                    last_code INTEGER,
                    last_latency_ms REAL,
                    last_ssl_days INTEGER,
                    last_ssl_expires_at TEXT,
                    last_error TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT,
                    consecutive_fails INTEGER NOT NULL DEFAULT 0,
                    down_notified INTEGER NOT NULL DEFAULT 0,
                    down_since TEXT,
                    last_ssl_alert_date TEXT
                );

                CREATE TABLE IF NOT EXISTS site_checks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_id INTEGER NOT NULL,
                    checked_at INTEGER NOT NULL,
                    ok INTEGER NOT NULL,
                    status_code INTEGER,
                    latency_ms REAL,
                    error TEXT NOT NULL DEFAULT ''
                );

                CREATE INDEX IF NOT EXISTS idx_site_checks_site_time
                    ON site_checks (site_id, checked_at DESC);

                CREATE TABLE IF NOT EXISTS site_pageviews (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    site_id INTEGER NOT NULL,
                    ts INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    visitor_hash TEXT NOT NULL,
                    path TEXT NOT NULL,
                    referrer TEXT NOT NULL DEFAULT '',
                    device TEXT NOT NULL DEFAULT 'desktop'
                );

                CREATE INDEX IF NOT EXISTS idx_site_pv_site_ts
                    ON site_pageviews (site_id, ts DESC);
                CREATE INDEX IF NOT EXISTS idx_site_pv_site_day
                    ON site_pageviews (site_id, day);
                """
            )
            defaults = get_env_defaults()
            now = utc_now_iso()
            for key, value in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
                    (key, json.dumps(value), now),
                )
            conn.commit()
        finally:
            conn.close()


def get_raw_settings() -> Dict[str, Any]:
    """Return all settings with real unmasked secret values (backend internal use only)."""
    defaults = get_env_defaults()
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        finally:
            conn.close()
    result = dict(defaults)
    for row in rows:
        key = row["key"]
        if key not in ALLOWED_SETTING_KEYS:
            continue
        try:
            result[key] = json.loads(row["value"])
        except json.JSONDecodeError:
            result[key] = row["value"]
    return result


def get_public_settings() -> Dict[str, Any]:
    """Return settings with secrets masked and has_* flags for UI/API."""
    raw = get_raw_settings()
    has_zabbix_token = bool(raw.get("zabbix_api_token"))
    has_telegram_token = bool(raw.get("telegram_bot_token"))
    public = dict(raw)
    public["zabbix_api_token"] = mask_secret(raw.get("zabbix_api_token"))
    public["telegram_bot_token"] = mask_secret(raw.get("telegram_bot_token"))
    public["has_zabbix_token"] = has_zabbix_token
    public["has_telegram_token"] = has_telegram_token
    return public


def update_settings(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Persist settings into SQLite. Masked/empty secret values preserve existing secrets."""
    current = get_raw_settings()
    now = utc_now_iso()

    with _lock:
        conn = get_connection()
        try:
            for key, val in payload.items():
                if key not in ALLOWED_SETTING_KEYS:
                    continue
                if key in SECRET_KEYS:
                    clear_flag = payload.get(f"clear_{key}", False)
                    if clear_flag:
                        val = ""
                    elif is_masked_or_empty(val if isinstance(val, str) else ""):
                        # Keep existing stored secret
                        val = current.get(key, "")
                    else:
                        val = str(val).strip()
                elif key == "zabbix_auth_mode":
                    val = str(val).strip().lower()
                    if val not in ("bearer", "body"):
                        val = "bearer"
                elif key == "quiet_hours_mode":
                    val = str(val).strip().lower()
                    if val not in ("critical_only", "pause_all"):
                        val = "critical_only"
                elif key in ("cache_ttl_seconds", "poll_interval_seconds", "trigger_min_severity", "for_minutes", "cooldown_minutes", "yucca_poll_seconds", "yucca_down_polls", "yucca_stale_seconds", "yucca_burst_threshold", "yucca_reminder_minutes"):
                    val = int(val)
                elif key in ("cpu_warn", "cpu_crit", "ram_warn", "ram_crit", "disk_warn", "disk_crit", "yucca_archive_low_hours"):
                    val = float(val)
                elif key in (
                    "verify_ssl",
                    "telegram_enabled",
                    "telegram_send_recovery",
                    "host_down_enabled",
                    "trigger_alerts_enabled",
                    "quiet_hours_enabled",
                    "yucca_enabled",
                ):
                    val = bool(val)
                else:
                    val = "" if val is None else str(val).strip()

                conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                    """,
                    (key, json.dumps(val), now),
                )
            conn.commit()
        finally:
            conn.close()
    return get_public_settings()


def export_config(include_secrets: bool = False) -> Dict[str, Any]:
    raw = get_raw_settings()
    settings_out = dict(raw)
    if not include_secrets:
        for sk in SECRET_KEYS:
            settings_out[sk] = ""
    return {
        "exported_at": utc_now_iso(),
        "version": 1,
        "includes_secrets": include_secrets,
        "settings": settings_out,
        "host_overrides": list_host_overrides(),
        "custom_rules": list_custom_rules(),
    }


def import_config(data: Dict[str, Any]) -> Dict[str, Any]:
    settings_part = data.get("settings")
    if isinstance(settings_part, dict):
        update_settings(settings_part)
    overrides = data.get("host_overrides")
    if isinstance(overrides, list):
        for item in overrides:
            if isinstance(item, dict) and item.get("hostid"):
                upsert_host_override(str(item["hostid"]), item)
    custom_rules = data.get("custom_rules")
    if isinstance(custom_rules, list):
        for rule in custom_rules:
            if isinstance(rule, dict) and rule.get("name") and rule.get("metric"):
                create_custom_rule(rule)
    return {
        "settings": get_public_settings(),
        "overrides_count": len(list_host_overrides()),
        "custom_rules_count": len(list_custom_rules()),
    }


# ---------- Host Overrides ----------

def list_host_overrides() -> List[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM host_overrides ORDER BY host_name, hostid").fetchall()
        finally:
            conn.close()
    return [_row_to_override(r) for r in rows]


def get_host_override(hostid: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM host_overrides WHERE hostid = ?", (str(hostid),)).fetchone()
        finally:
            conn.close()
    return _row_to_override(row) if row else None


def upsert_host_override(hostid: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    now = utc_now_iso()
    def _opt_float(v: Any) -> Optional[float]:
        if v is None or v == "":
            return None
        return float(v)

    def _opt_int(v: Any) -> Optional[int]:
        if v is None or v == "":
            return None
        if isinstance(v, bool):
            return 1 if v else 0
        return int(v)

    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO host_overrides (
                    hostid, host_name, alerts_disabled,
                    cpu_warn, cpu_crit, ram_warn, ram_crit, disk_warn, disk_crit,
                    host_down_enabled, trigger_min_severity, note, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(hostid) DO UPDATE SET
                    host_name=excluded.host_name,
                    alerts_disabled=excluded.alerts_disabled,
                    cpu_warn=excluded.cpu_warn,
                    cpu_crit=excluded.cpu_crit,
                    ram_warn=excluded.ram_warn,
                    ram_crit=excluded.ram_crit,
                    disk_warn=excluded.disk_warn,
                    disk_crit=excluded.disk_crit,
                    host_down_enabled=excluded.host_down_enabled,
                    trigger_min_severity=excluded.trigger_min_severity,
                    note=excluded.note,
                    updated_at=excluded.updated_at
                """,
                (
                    str(hostid),
                    str(payload.get("host_name") or ""),
                    1 if payload.get("alerts_disabled") else 0,
                    _opt_float(payload.get("cpu_warn")),
                    _opt_float(payload.get("cpu_crit")),
                    _opt_float(payload.get("ram_warn")),
                    _opt_float(payload.get("ram_crit")),
                    _opt_float(payload.get("disk_warn")),
                    _opt_float(payload.get("disk_crit")),
                    _opt_int(payload.get("host_down_enabled")),
                    _opt_int(payload.get("trigger_min_severity")),
                    str(payload.get("note") or ""),
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return get_host_override(hostid) or {}


def delete_host_override(hostid: str) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM host_overrides WHERE hostid = ?", (str(hostid),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def _row_to_override(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "hostid": row["hostid"],
        "host_name": row["host_name"] or "",
        "alerts_disabled": bool(row["alerts_disabled"]),
        "cpu_warn": row["cpu_warn"],
        "cpu_crit": row["cpu_crit"],
        "ram_warn": row["ram_warn"],
        "ram_crit": row["ram_crit"],
        "disk_warn": row["disk_warn"],
        "disk_crit": row["disk_crit"],
        "host_down_enabled": None if row["host_down_enabled"] is None else bool(row["host_down_enabled"]),
        "trigger_min_severity": row["trigger_min_severity"],
        "note": row["note"] or "",
        "updated_at": row["updated_at"],
    }


# ---------- Alert States ----------

def get_all_alert_states() -> Dict[str, Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM alert_states").fetchall()
        finally:
            conn.close()
    return {r["dedup_key"]: dict(r) for r in rows}


def upsert_alert_state(state: Dict[str, Any]) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO alert_states (
                    dedup_key, hostid, host_name, metric_or_trigger, severity,
                    status, first_seen_at, last_seen_at, last_notified_at,
                    last_value, threshold, firing_notified
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(dedup_key) DO UPDATE SET
                    host_name=excluded.host_name,
                    severity=excluded.severity,
                    status=excluded.status,
                    first_seen_at=excluded.first_seen_at,
                    last_seen_at=excluded.last_seen_at,
                    last_notified_at=excluded.last_notified_at,
                    last_value=excluded.last_value,
                    threshold=excluded.threshold,
                    firing_notified=excluded.firing_notified
                """,
                (
                    state["dedup_key"],
                    state["hostid"],
                    state.get("host_name", ""),
                    state["metric_or_trigger"],
                    state["severity"],
                    state["status"],
                    state["first_seen_at"],
                    state["last_seen_at"],
                    state.get("last_notified_at"),
                    state.get("last_value", ""),
                    state.get("threshold", ""),
                    1 if state.get("firing_notified") else 0,
                ),
            )
            conn.commit()
        finally:
            conn.close()


def delete_alert_state(dedup_key: str) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute("DELETE FROM alert_states WHERE dedup_key = ?", (dedup_key,))
            conn.commit()
        finally:
            conn.close()


# ---------- Alert History ----------

def add_alert_history(
    *,
    dedup_key: str,
    event_type: str,
    hostid: str,
    host_name: str,
    host_ip: str,
    metric_or_trigger: str,
    severity: str,
    value: str,
    threshold: str,
    message: str,
    delivery_status: str,
    error_message: str = "",
    attempts: int = 1,
) -> int:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO alert_history (
                    created_at, dedup_key, event_type, hostid, host_name, host_ip,
                    metric_or_trigger, severity, value, threshold, message,
                    delivery_status, error_message, attempts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utc_now_iso(),
                    dedup_key,
                    event_type,
                    str(hostid),
                    host_name,
                    host_ip,
                    metric_or_trigger,
                    severity,
                    value,
                    threshold,
                    message,
                    delivery_status,
                    error_message,
                    attempts,
                ),
            )
            conn.commit()
            return int(cur.lastrowid or 0)
        finally:
            conn.close()


def get_alert_history(limit: int = 100) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), 1000))
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM alert_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


# ---------- Mutes ----------

def add_mute(
    scope: str,
    hostid: Optional[str],
    host_name: str,
    reason: str,
    muted_until: Optional[str],
) -> Dict[str, Any]:
    now = utc_now_iso()
    scope = "host" if scope == "host" and hostid else "all"
    with _lock:
        conn = get_connection()
        try:
            # Replace existing active mute for same scope/host
            if scope == "all":
                conn.execute("DELETE FROM alert_mutes WHERE scope = 'all'")
            else:
                conn.execute("DELETE FROM alert_mutes WHERE scope = 'host' AND hostid = ?", (str(hostid),))
            cur = conn.execute(
                """
                INSERT INTO alert_mutes (scope, hostid, host_name, reason, muted_until, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (scope, str(hostid) if hostid else None, host_name or "", reason or "", muted_until, now),
            )
            conn.commit()
            mute_id = int(cur.lastrowid or 0)
            row = conn.execute("SELECT * FROM alert_mutes WHERE id = ?", (mute_id,)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else {}


def list_active_mutes() -> List[Dict[str, Any]]:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            # Purge expired mutes
            conn.execute(
                "DELETE FROM alert_mutes WHERE muted_until IS NOT NULL AND muted_until <= ?",
                (now,),
            )
            conn.commit()
            rows = conn.execute("SELECT * FROM alert_mutes ORDER BY id DESC").fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def delete_mute(mute_id: int) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM alert_mutes WHERE id = ?", (int(mute_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def is_muted(hostid: str) -> Optional[Dict[str, Any]]:
    mutes = list_active_mutes()
    for m in mutes:
        if m["scope"] == "all":
            return m
    for m in mutes:
        if m["scope"] == "host" and str(m.get("hostid")) == str(hostid):
            return m
    return None


# ---------- Custom Alert Rules ----------

ALLOWED_RULE_METRICS = {"disk_free_gb", "disk_used_pct", "cpu_pct", "ram_pct"}
ALLOWED_RULE_OPERATORS = {"<", "<=", ">", ">="}
ALLOWED_RULE_SEVERITIES = {"warning", "critical"}


def _row_to_custom_rule(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "name": row["name"] or "",
        "enabled": bool(row["enabled"]),
        "hostid": row["hostid"] or "",
        "host_name": row["host_name"] or "",
        "metric": row["metric"],
        "mount_point": row["mount_point"] or "",
        "operator": row["operator"],
        "threshold": float(row["threshold"]),
        "severity": row["severity"] or "warning",
        "message_template": row["message_template"] or "",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _normalize_rule_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    name = str(payload.get("name") or "").strip()
    if not name:
        raise ValueError("Укажите название правила")

    metric = str(payload.get("metric") or "").strip()
    if metric not in ALLOWED_RULE_METRICS:
        raise ValueError(f"Неподдерживаемая метрика: {metric}")

    operator = str(payload.get("operator") or "").strip()
    if operator not in ALLOWED_RULE_OPERATORS:
        raise ValueError(f"Неподдерживаемый оператор: {operator}")

    severity = str(payload.get("severity") or "warning").strip().lower()
    if severity not in ALLOWED_RULE_SEVERITIES:
        severity = "warning"

    try:
        threshold = float(payload.get("threshold"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Укажите числовое значение порога") from exc

    mount_point = str(payload.get("mount_point") or "").strip()
    if metric not in ("disk_free_gb", "disk_used_pct"):
        mount_point = ""

    return {
        "name": name,
        "enabled": 1 if payload.get("enabled", True) else 0,
        "hostid": str(payload.get("hostid") or "").strip(),
        "host_name": str(payload.get("host_name") or "").strip(),
        "metric": metric,
        "mount_point": mount_point,
        "operator": operator,
        "threshold": threshold,
        "severity": severity,
        "message_template": str(payload.get("message_template") or "").strip(),
    }


def list_custom_rules() -> List[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM custom_alert_rules ORDER BY id DESC").fetchall()
        finally:
            conn.close()
    return [_row_to_custom_rule(r) for r in rows]


def get_custom_rule(rule_id: int) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM custom_alert_rules WHERE id = ?", (int(rule_id),)).fetchone()
        finally:
            conn.close()
    return _row_to_custom_rule(row) if row else None


def create_custom_rule(payload: Dict[str, Any]) -> Dict[str, Any]:
    data = _normalize_rule_payload(payload)
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO custom_alert_rules (
                    name, enabled, hostid, host_name, metric, mount_point,
                    operator, threshold, severity, message_template,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    data["name"],
                    data["enabled"],
                    data["hostid"],
                    data["host_name"],
                    data["metric"],
                    data["mount_point"],
                    data["operator"],
                    data["threshold"],
                    data["severity"],
                    data["message_template"],
                    now,
                    now,
                ),
            )
            conn.commit()
            rule_id = int(cur.lastrowid or 0)
            row = conn.execute("SELECT * FROM custom_alert_rules WHERE id = ?", (rule_id,)).fetchone()
        finally:
            conn.close()
    return _row_to_custom_rule(row) if row else {}


def update_custom_rule(rule_id: int, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    data = _normalize_rule_payload(payload)
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                UPDATE custom_alert_rules SET
                    name = ?, enabled = ?, hostid = ?, host_name = ?,
                    metric = ?, mount_point = ?, operator = ?, threshold = ?,
                    severity = ?, message_template = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    data["name"],
                    data["enabled"],
                    data["hostid"],
                    data["host_name"],
                    data["metric"],
                    data["mount_point"],
                    data["operator"],
                    data["threshold"],
                    data["severity"],
                    data["message_template"],
                    now,
                    int(rule_id),
                ),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM custom_alert_rules WHERE id = ?", (int(rule_id),)).fetchone()
        finally:
            conn.close()
    return _row_to_custom_rule(row) if row else None


def delete_custom_rule(rule_id: int) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM custom_alert_rules WHERE id = ?", (int(rule_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


# ---------- Yucca Cameras, Directory, Incidents & Meta ----------

def yucca_get_meta(key: str, default: Any = None) -> Any:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT value FROM yucca_meta WHERE key = ?", (key,)).fetchone()
        finally:
            conn.close()
    if not row:
        return default
    try:
        return json.loads(row["value"])
    except json.JSONDecodeError:
        return row["value"]


def yucca_set_meta(key: str, value: Any) -> None:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO yucca_meta (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
                """,
                (key, json.dumps(value, ensure_ascii=False), now),
            )
            conn.commit()
        finally:
            conn.close()


def yucca_get_directory() -> Dict[str, Dict[str, str]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT cam_id, cam_name, cam_slug FROM yucca_directory").fetchall()
        finally:
            conn.close()
    return {
        str(r["cam_id"]): {"name": r["cam_name"] or "", "slug": r["cam_slug"] or ""}
        for r in rows
    }


def yucca_upsert_directory_entry(cam_id: str, cam_name: str, cam_slug: str = "") -> None:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO yucca_directory (cam_id, cam_name, cam_slug, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(cam_id) DO UPDATE SET
                    cam_name=excluded.cam_name,
                    cam_slug=excluded.cam_slug,
                    updated_at=excluded.updated_at
                """,
                (str(cam_id).strip(), str(cam_name).strip(), str(cam_slug).strip(), now),
            )
            # Also reflect immediately in cached camera snapshot
            conn.execute(
                """
                UPDATE yucca_cameras SET cam_name = ?, cam_slug = ?, name_source = 'directory', updated_at = ?
                WHERE cam_id = ?
                """,
                (str(cam_name).strip(), str(cam_slug).strip(), now, str(cam_id).strip()),
            )
            conn.commit()
        finally:
            conn.close()


def yucca_list_cameras() -> List[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM yucca_cameras").fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def yucca_get_camera(cam_id: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM yucca_cameras WHERE cam_id = ?", (str(cam_id),)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else None


def yucca_save_cameras(cameras: List[Dict[str, Any]]) -> None:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            for c in cameras:
                conn.execute(
                    """
                    INSERT INTO yucca_cameras (
                        cam_id, host, cam_name, cam_slug, name_source,
                        running, archive_hours, last_clock, status, down_streak,
                        running_itemid, archive_itemid, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(cam_id) DO UPDATE SET
                        host=excluded.host,
                        cam_name=excluded.cam_name,
                        cam_slug=excluded.cam_slug,
                        name_source=excluded.name_source,
                        running=excluded.running,
                        archive_hours=excluded.archive_hours,
                        last_clock=excluded.last_clock,
                        status=excluded.status,
                        down_streak=excluded.down_streak,
                        running_itemid=excluded.running_itemid,
                        archive_itemid=excluded.archive_itemid,
                        updated_at=excluded.updated_at
                    """,
                    (
                        str(c["cam_id"]),
                        str(c.get("host") or "Dubr-Serv-Video"),
                        str(c.get("cam_name") or ""),
                        str(c.get("cam_slug") or ""),
                        str(c.get("name_source") or "fallback"),
                        None if c.get("running") is None else int(c["running"]),
                        None if c.get("archive_hours") is None else float(c["archive_hours"]),
                        int(c.get("last_clock") or 0),
                        str(c.get("status") or "STALE"),
                        int(c.get("down_streak") or 0),
                        str(c.get("running_itemid") or ""),
                        str(c.get("archive_itemid") or ""),
                        now,
                    ),
                )
            conn.commit()
        finally:
            conn.close()


def yucca_get_active_incident(host: str, cam_id: str, event_type: str) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute(
                """
                SELECT * FROM yucca_incidents
                WHERE host = ? AND cam_id = ? AND event_type = ? AND status IN ('OPEN', 'ACK')
                ORDER BY id DESC LIMIT 1
                """,
                (host, str(cam_id), event_type),
            ).fetchone()
        finally:
            conn.close()
    return dict(row) if row else None


def yucca_create_incident(
    *,
    host: str,
    cam_id: str,
    cam_name: str,
    cam_slug: str,
    event_type: str,
    reason: str,
    archive_hours: Optional[float] = None,
    last_notified_at: Optional[str] = None,
) -> Dict[str, Any]:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO yucca_incidents (
                    host, cam_id, cam_name, cam_slug, event_type,
                    status, reason, archive_hours, started_at, last_notified_at
                ) VALUES (?, ?, ?, ?, ?, 'OPEN', ?, ?, ?, ?)
                """,
                (host, str(cam_id), cam_name, cam_slug, event_type, reason, archive_hours, now, last_notified_at),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM yucca_incidents WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else {}


def yucca_update_incident_notified(incident_id: int, ts: str) -> None:
    with _lock:
        conn = get_connection()
        try:
            conn.execute("UPDATE yucca_incidents SET last_notified_at = ? WHERE id = ?", (ts, int(incident_id)))
            conn.commit()
        finally:
            conn.close()


def yucca_ack_incident(incident_id: int) -> Optional[Dict[str, Any]]:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE yucca_incidents SET status = 'ACK', acked_at = ? WHERE id = ? AND status = 'OPEN'",
                (now, int(incident_id)),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM yucca_incidents WHERE id = ?", (int(incident_id),)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else None


def yucca_resolve_incident(incident_id: int) -> Optional[Dict[str, Any]]:
    now = utc_now_iso()
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "UPDATE yucca_incidents SET status = 'RESOLVED', resolved_at = ? WHERE id = ? AND status IN ('OPEN', 'ACK')",
                (now, int(incident_id)),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM yucca_incidents WHERE id = ?", (int(incident_id),)).fetchone()
        finally:
            conn.close()
    return dict(row) if row else None


def yucca_list_incidents(limit: int = 100) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit), 500))
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM yucca_incidents ORDER BY CASE WHEN status='OPEN' THEN 0 WHEN status='ACK' THEN 1 ELSE 2 END, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


# ---------- Websites / HTTP Monitoring ----------

def _normalize_site_row(row: Any) -> Dict[str, Any]:
    d = dict(row)
    d["enabled"] = bool(d.get("enabled"))
    d["verify_ssl"] = bool(d.get("verify_ssl"))
    d["down_notified"] = bool(d.get("down_notified"))
    return d


def list_sites() -> List[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute("SELECT * FROM sites ORDER BY CASE WHEN last_status='down' THEN 0 WHEN last_status='unknown' THEN 1 ELSE 2 END, lower(name)").fetchall()
        finally:
            conn.close()
    return [_normalize_site_row(r) for r in rows]


def get_site(site_id: int) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = get_connection()
        try:
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (int(site_id),)).fetchone()
        finally:
            conn.close()
    return _normalize_site_row(row) if row else None


def create_site(data: Dict[str, Any]) -> Dict[str, Any]:
    name = str(data.get("name") or "").strip()
    url = str(data.get("url") or "").strip()
    enabled = 1 if data.get("enabled", True) else 0
    expected_status = max(100, min(599, int(data.get("expected_status") or 200)))
    timeout_sec = max(2, min(60, int(data.get("timeout_sec") or 10)))
    verify_ssl = 1 if data.get("verify_ssl", True) else 0
    ssl_warn_days = max(1, min(180, int(data.get("ssl_warn_days") or 14)))
    check_interval_sec = max(15, min(3600, int(data.get("check_interval_sec") or 60)))
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO sites (name, url, enabled, expected_status, timeout_sec, verify_ssl, ssl_warn_days, check_interval_sec)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (name, url, enabled, expected_status, timeout_sec, verify_ssl, ssl_warn_days, check_interval_sec),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (int(cur.lastrowid or 0),)).fetchone()
        finally:
            conn.close()
    return _normalize_site_row(row)


def update_site(site_id: int, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    current = get_site(site_id)
    if not current:
        return None
    name = str(data.get("name", current["name"])).strip()
    url = str(data.get("url", current["url"])).strip()
    enabled = 1 if data.get("enabled", current["enabled"]) else 0
    expected_status = max(100, min(599, int(data.get("expected_status", current["expected_status"]) or 200)))
    timeout_sec = max(2, min(60, int(data.get("timeout_sec", current["timeout_sec"]) or 10)))
    verify_ssl = 1 if data.get("verify_ssl", current["verify_ssl"]) else 0
    ssl_warn_days = max(1, min(180, int(data.get("ssl_warn_days", current["ssl_warn_days"]) or 14)))
    check_interval_sec = max(15, min(3600, int(data.get("check_interval_sec", current["check_interval_sec"]) or 60)))
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                UPDATE sites
                SET name=?, url=?, enabled=?, expected_status=?, timeout_sec=?, verify_ssl=?, ssl_warn_days=?, check_interval_sec=?
                WHERE id=?
                """,
                (name, url, enabled, expected_status, timeout_sec, verify_ssl, ssl_warn_days, check_interval_sec, int(site_id)),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM sites WHERE id = ?", (int(site_id),)).fetchone()
        finally:
            conn.close()
    return _normalize_site_row(row) if row else None


def delete_site(site_id: int) -> bool:
    with _lock:
        conn = get_connection()
        try:
            cur = conn.execute("DELETE FROM sites WHERE id = ?", (int(site_id),))
            conn.execute("DELETE FROM site_checks WHERE site_id = ?", (int(site_id),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def save_site_check(
    site_id: int,
    *,
    ok: bool,
    status_code: Optional[int],
    latency_ms: Optional[float],
    ssl_days: Optional[int],
    ssl_expires_at: Optional[str],
    error: str,
    checked_at_iso: str,
    checked_at_ts: int,
    consecutive_fails: int,
    down_notified: bool,
    down_since: Optional[str],
    last_ssl_alert_date: Optional[str],
) -> None:
    cutoff = checked_at_ts - 7 * 86400
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                """
                UPDATE sites
                SET last_status=?, last_code=?, last_latency_ms=?, last_ssl_days=?, last_ssl_expires_at=?,
                    last_error=?, last_checked_at=?, consecutive_fails=?, down_notified=?, down_since=?, last_ssl_alert_date=?
                WHERE id=?
                """,
                (
                    "up" if ok else "down",
                    status_code,
                    latency_ms,
                    ssl_days,
                    ssl_expires_at,
                    error or "",
                    checked_at_iso,
                    int(consecutive_fails),
                    1 if down_notified else 0,
                    down_since,
                    last_ssl_alert_date,
                    int(site_id),
                ),
            )
            conn.execute(
                "INSERT INTO site_checks (site_id, checked_at, ok, status_code, latency_ms, error) VALUES (?, ?, ?, ?, ?, ?)",
                (int(site_id), int(checked_at_ts), 1 if ok else 0, status_code, latency_ms, error or ""),
            )
            conn.execute("DELETE FROM site_checks WHERE checked_at < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()


def get_site_history(site_id: int, hours: int = 24) -> List[Dict[str, Any]]:
    import time as _time
    hours = max(1, min(168, int(hours or 24)))
    since = int(_time.time()) - hours * 3600
    with _lock:
        conn = get_connection()
        try:
            rows = conn.execute(
                "SELECT checked_at, ok, status_code, latency_ms, error FROM site_checks WHERE site_id = ? AND checked_at >= ? ORDER BY checked_at ASC",
                (int(site_id), since),
            ).fetchall()
        finally:
            conn.close()
    return [dict(r) for r in rows]


def record_site_pageview(
    site_id: int,
    *,
    ts: int,
    day: str,
    visitor_hash: str,
    path: str,
    referrer: str,
    device: str,
) -> None:
    cutoff = ts - 30 * 86400
    with _lock:
        conn = get_connection()
        try:
            conn.execute(
                "INSERT INTO site_pageviews (site_id, ts, day, visitor_hash, path, referrer, device) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (int(site_id), int(ts), day, visitor_hash, path[:300], referrer[:300], device),
            )
            conn.execute("DELETE FROM site_pageviews WHERE ts < ?", (cutoff,))
            conn.commit()
        finally:
            conn.close()


def get_site_analytics(site_id: int, days: int = 7) -> Dict[str, Any]:
    import time as _time
    from datetime import datetime as _dt, timedelta as _td
    days = max(1, min(30, int(days or 7)))
    now_dt = _dt.now()
    now_ts = int(_time.time())
    since_ts = now_ts - days * 86400
    today = now_dt.strftime("%Y-%m-%d")
    online_since = now_ts - 300
    with _lock:
        conn = get_connection()
        try:
            online_5m = conn.execute(
                "SELECT COUNT(DISTINCT visitor_hash) FROM site_pageviews WHERE site_id=? AND ts>=?",
                (int(site_id), online_since),
            ).fetchone()[0]
            views_today, visitors_today = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT visitor_hash) FROM site_pageviews WHERE site_id=? AND day=?",
                (int(site_id), today),
            ).fetchone()
            views_total, visitors_total = conn.execute(
                "SELECT COUNT(*), COUNT(DISTINCT visitor_hash) FROM site_pageviews WHERE site_id=? AND ts>=?",
                (int(site_id), since_ts),
            ).fetchone()
            daily_rows = conn.execute(
                "SELECT day, COUNT(*) AS views, COUNT(DISTINCT visitor_hash) AS visitors FROM site_pageviews WHERE site_id=? AND ts>=? GROUP BY day ORDER BY day ASC",
                (int(site_id), since_ts),
            ).fetchall()
            today_ts_rows = conn.execute(
                "SELECT ts FROM site_pageviews WHERE site_id=? AND day=?",
                (int(site_id), today),
            ).fetchall()
            top_pages = conn.execute(
                "SELECT path, COUNT(*) AS cnt FROM site_pageviews WHERE site_id=? AND ts>=? GROUP BY path ORDER BY cnt DESC LIMIT 10",
                (int(site_id), since_ts),
            ).fetchall()
            top_refs = conn.execute(
                "SELECT referrer, COUNT(*) AS cnt FROM site_pageviews WHERE site_id=? AND ts>=? AND referrer != '' GROUP BY referrer ORDER BY cnt DESC LIMIT 10",
                (int(site_id), since_ts),
            ).fetchall()
            dev_rows = conn.execute(
                "SELECT device, COUNT(*) AS cnt FROM site_pageviews WHERE site_id=? AND ts>=? GROUP BY device",
                (int(site_id), since_ts),
            ).fetchall()
        finally:
            conn.close()

    daily_map = {r[0]: (int(r[1]), int(r[2])) for r in daily_rows}
    daily_series = []
    for i in range(days - 1, -1, -1):
        d_str = (now_dt - _td(days=i)).strftime("%Y-%m-%d")
        v, u = daily_map.get(d_str, (0, 0))
        daily_series.append({"day": d_str, "views": v, "visitors": u})

    hour_counts = {h: 0 for h in range(24)}
    for r in today_ts_rows:
        hr = _dt.fromtimestamp(int(r[0])).hour
        hour_counts[hr] = hour_counts.get(hr, 0) + 1
    hourly_today = [{"hour": f"{h:02d}", "views": hour_counts[h]} for h in range(24)]

    devices = {"desktop": 0, "mobile": 0}
    for r in dev_rows:
        devices[r[0] or "desktop"] = int(r[1])
    return {
        "days": days,
        "online_5m": int(online_5m or 0),
        "views_today": int(views_today or 0),
        "visitors_today": int(visitors_today or 0),
        "views_total": int(views_total or 0),
        "visitors_total": int(visitors_total or 0),
        "daily_series": daily_series,
        "hourly_today": hourly_today,
        "top_pages": [{"path": r[0], "count": int(r[1])} for r in top_pages],
        "top_referrers": [{"referrer": r[0], "count": int(r[1])} for r in top_refs],
        "devices": devices,
    }
