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

                CREATE INDEX IF NOT EXISTS idx_alert_history_created_at
                    ON alert_history (created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_alert_mutes_scope_host
                    ON alert_mutes (scope, hostid);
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
                elif key in ("cache_ttl_seconds", "poll_interval_seconds", "trigger_min_severity", "for_minutes", "cooldown_minutes"):
                    val = int(val)
                elif key in ("cpu_warn", "cpu_crit", "ram_warn", "ram_crit", "disk_warn", "disk_crit"):
                    val = float(val)
                elif key in (
                    "verify_ssl",
                    "telegram_enabled",
                    "telegram_send_recovery",
                    "host_down_enabled",
                    "trigger_alerts_enabled",
                    "quiet_hours_enabled",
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
