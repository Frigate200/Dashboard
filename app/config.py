import os
import secrets
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.getenv("DB_PATH", str(DATA_DIR / "dashboard.db")))
STATIC_DIR = BASE_DIR / "static"

AUTH_ENABLED = os.getenv("AUTH_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
AUTH_USERNAME = os.getenv("AUTH_USERNAME", "admin")
AUTH_PASSWORD = os.getenv("AUTH_PASSWORD", "")

# Mask placeholder used by API/UI so saving settings without changing a secret preserves it
MASK_VALUE = "••••••••"


def get_env_defaults() -> dict:
    """Return initial default settings seeded from environment variables."""
    return {
        # Zabbix
        "zabbix_url": os.getenv("ZABBIX_URL", "").strip(),
        "zabbix_api_token": os.getenv("ZABBIX_API_TOKEN", "").strip(),
        "zabbix_auth_mode": os.getenv("ZABBIX_AUTH_MODE", "bearer").strip().lower() or "bearer",
        "zabbix_host_group": os.getenv("ZABBIX_HOST_GROUP", "").strip(),
        "cache_ttl_seconds": _int_env("CACHE_TTL_SECONDS", 30, min_val=5, max_val=3600),
        "verify_ssl": _bool_env("VERIFY_SSL", True),
        # Telegram
        "telegram_enabled": _bool_env("TELEGRAM_ENABLED", False),
        "telegram_bot_token": os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
        "telegram_chat_id": os.getenv("TELEGRAM_CHAT_ID", "").strip(),
        "telegram_thread_id": os.getenv("TELEGRAM_THREAD_ID", "").strip(),
        "telegram_proxy": os.getenv("TELEGRAM_PROXY", "").strip(),
        "telegram_parse_mode": "HTML",
        "telegram_language": os.getenv("TELEGRAM_LANGUAGE", "ru").strip() or "ru",
        "telegram_send_recovery": _bool_env("TELEGRAM_SEND_RECOVERY", True),
        # Panel general
        "poll_interval_seconds": _int_env("POLL_INTERVAL_SECONDS", 60, min_val=10, max_val=3600),
        "theme": os.getenv("PANEL_THEME", "dark").strip() or "dark",
        "units": os.getenv("PANEL_UNITS", "binary").strip() or "binary",
        "tracker_base_url": (os.getenv("TRACKER_BASE_URL", "https://stats.it-kre.site").strip().rstrip("/")),
        # Alert rules & thresholds
        "cpu_warn": _float_env("ALERT_CPU_WARN", 80.0),
        "cpu_crit": _float_env("ALERT_CPU_CRIT", 95.0),
        "ram_warn": _float_env("ALERT_RAM_WARN", 85.0),
        "ram_crit": _float_env("ALERT_RAM_CRIT", 95.0),
        "disk_warn": _float_env("ALERT_DISK_WARN", 85.0),
        "disk_crit": _float_env("ALERT_DISK_CRIT", 95.0),
        "host_down_enabled": _bool_env("ALERT_HOST_DOWN", True),
        "trigger_alerts_enabled": _bool_env("ALERT_TRIGGERS_ENABLED", True),
        "trigger_min_severity": _int_env("ALERT_TRIGGER_MIN_SEVERITY", 3, min_val=0, max_val=5),
        # Anti-spam
        "for_minutes": _int_env("ALERT_FOR_MINUTES", 2, min_val=0, max_val=1440),
        "cooldown_minutes": _int_env("ALERT_COOLDOWN_MINUTES", 30, min_val=1, max_val=10080),
        # Quiet hours
        "quiet_hours_enabled": _bool_env("QUIET_HOURS_ENABLED", False),
        "quiet_hours_start": os.getenv("QUIET_HOURS_START", "02:00").strip() or "02:00",
        "quiet_hours_end": os.getenv("QUIET_HOURS_END", "06:00").strip() or "06:00",
        "quiet_hours_mode": os.getenv("QUIET_HOURS_MODE", "critical_only").strip() or "critical_only",
        # Yucca Video Monitoring
        "yucca_enabled": _bool_env("YUCCA_ENABLED", True),
        "yucca_host": (os.getenv("YUCCA_HOST") or os.getenv("ZABBIX_HOST") or "Dubr-Serv-Video").strip(),
        "yucca_poll_seconds": _int_env("YUCCA_POLL_SECONDS", 30, min_val=15, max_val=300),
        "yucca_down_polls": _int_env("DOWN_POLLS", 2, min_val=1, max_val=20),
        "yucca_stale_seconds": _int_env("STALE_SECONDS", 360, min_val=30, max_val=3600),
        "yucca_burst_threshold": _int_env("BURST_THRESHOLD", 5, min_val=2, max_val=100),
        "yucca_reminder_minutes": _int_env("YUCCA_REMINDER_MINUTES", 60, min_val=5, max_val=1440),
        "yucca_archive_low_hours": _float_env("YUCCA_ARCHIVE_LOW_HOURS", 0.0),
        "yucca_cameras_json": os.getenv("YUCCA_CAMERAS_JSON", "").strip(),
    }


def mask_secret(value: Optional[str]) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return MASK_VALUE
    return f"{value[:4]}…{value[-4:]}"


def is_masked_or_empty(value: Optional[str]) -> bool:
    if value is None:
        return True
    stripped = value.strip()
    if not stripped:
        return True
    if MASK_VALUE in stripped or "…" in stripped:
        return True
    return False


def verify_basic_auth(username: str, password: str) -> bool:
    if not AUTH_PASSWORD:
        return True
    return (
        secrets.compare_digest(username.encode("utf-8"), AUTH_USERNAME.encode("utf-8"))
        and secrets.compare_digest(password.encode("utf-8"), AUTH_PASSWORD.encode("utf-8"))
    )


def _bool_env(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int_env(name: str, default: int, min_val: Optional[int] = None, max_val: Optional[int] = None) -> int:
    raw = os.getenv(name)
    try:
        val = int(raw) if raw is not None and raw.strip() != "" else default
    except ValueError:
        val = default
    if min_val is not None:
        val = max(min_val, val)
    if max_val is not None:
        val = min(max_val, val)
    return val


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    try:
        return float(raw) if raw is not None and raw.strip() != "" else default
    except ValueError:
        return default
