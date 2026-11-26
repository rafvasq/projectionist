"""
config.py
Unified YAML + environment-variable configuration loader for Projectionist.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

import yaml

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_FILENAME = "config.yaml"

KNOWN_ROOT_KEYS = {
    "plex",
    "ai",
    "overseerr",
    "radarr",
    "sonarr",
    "channels",
    "sources",
    "plugins",
    "collections",
    "users",
}


def get_project_root() -> Path:
    """Return repository root directory."""
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """Return path to persistent data directory."""
    env_dir = os.environ.get("PROJECTIONIST_DATA_DIR")
    data_dir = Path(env_dir) if env_dir else (get_project_root() / "data")
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


def _ensure_dict(parent: dict[str, Any], key: str) -> dict[str, Any]:
    val = parent.get(key)
    if not isinstance(val, dict):
        val = {}
        parent[key] = val
    return val


def load_config(config_path: Optional[str | Path] = None) -> dict[str, Any]:
    """
    Load configuration from YAML file and overlay environment variable overrides.
    Normalizes nested `channels.*` and `plugins.*` dictionaries.
    """
    if config_path:
        target = Path(config_path)
    else:
        candidates = [
            get_project_root() / DEFAULT_CONFIG_FILENAME,
            Path("/app/config.yaml"),
            Path(DEFAULT_CONFIG_FILENAME),
        ]
        target = next((p for p in candidates if p.exists()), candidates[0])

    config: dict[str, Any] = {}
    if target.exists():
        try:
            with open(target, "r", encoding="utf-8") as f:
                loaded = yaml.safe_load(f)
                if isinstance(loaded, dict):
                    config = loaded
                elif loaded is not None:
                    raise ValueError(f"Configuration root in {target} must be a YAML mapping")
        except yaml.YAMLError as exc:
            raise ValueError(f"Invalid YAML syntax in {target}: {exc}") from exc
        except OSError as exc:
            raise ValueError(f"Could not read configuration file {target}: {exc}") from exc

    for section in ("plex", "ai", "overseerr", "radarr", "sonarr", "channels", "sources", "plugins", "collections"):
        _ensure_dict(config, section)

    for channel in ("whatsapp", "telegram", "discord"):
        _ensure_dict(config["channels"], channel)
    _ensure_dict(config["channels"]["whatsapp"], "templates")

    for plugin in ("cleaner", "curator", "digest"):
        _ensure_dict(config["plugins"], plugin)

    if not isinstance(config.get("users"), list):
        config["users"] = []

    # Environment variable overrides
    if "PLEX_URL" in os.environ:
        config["plex"]["url"] = os.environ["PLEX_URL"]
    if "PLEX_TOKEN" in os.environ:
        config["plex"]["token"] = os.environ["PLEX_TOKEN"]
    if "PLEX_LIBRARY" in os.environ:
        config["plex"]["library"] = os.environ["PLEX_LIBRARY"]
    if "PLEX_TV_LIBRARY" in os.environ:
        config["plex"]["tv_library"] = os.environ["PLEX_TV_LIBRARY"]

    if "GEMINI_API_KEY" in os.environ:
        config["ai"]["api_key"] = os.environ["GEMINI_API_KEY"]
    if "OLLAMA_API_BASE" in os.environ:
        config["ai"]["base_url"] = os.environ["OLLAMA_API_BASE"]

    if "OVERSEERR_URL" in os.environ:
        config["overseerr"]["url"] = os.environ["OVERSEERR_URL"]
    if "OVERSEERR_API_KEY" in os.environ:
        config["overseerr"]["api_key"] = os.environ["OVERSEERR_API_KEY"]
    if "OVERSEERR_WEBHOOK_SECRET" in os.environ:
        config["overseerr"]["webhook_secret"] = os.environ["OVERSEERR_WEBHOOK_SECRET"]

    if "RADARR_URL" in os.environ:
        config["radarr"]["url"] = os.environ["RADARR_URL"]
    if "RADARR_API_KEY" in os.environ:
        config["radarr"]["api_key"] = os.environ["RADARR_API_KEY"]

    if "SONARR_URL" in os.environ:
        config["sonarr"]["url"] = os.environ["SONARR_URL"]
    if "SONARR_API_KEY" in os.environ:
        config["sonarr"]["api_key"] = os.environ["SONARR_API_KEY"]

    wa_cfg = config["channels"]["whatsapp"]
    if "TWILIO_ACCOUNT_SID" in os.environ:
        wa_cfg["twilio_account_sid"] = os.environ["TWILIO_ACCOUNT_SID"]
    if "TWILIO_AUTH_TOKEN" in os.environ:
        wa_cfg["twilio_auth_token"] = os.environ["TWILIO_AUTH_TOKEN"]
    if "TWILIO_PHONE_NUMBER" in os.environ:
        wa_cfg["twilio_phone_number"] = os.environ["TWILIO_PHONE_NUMBER"]

    if "TELEGRAM_BOT_TOKEN" in os.environ:
        config["channels"]["telegram"]["bot_token"] = os.environ["TELEGRAM_BOT_TOKEN"]
    if "DISCORD_BOT_TOKEN" in os.environ:
        config["channels"]["discord"]["bot_token"] = os.environ["DISCORD_BOT_TOKEN"]

    return config


def validate_config(cfg: dict[str, Any]) -> list[str]:
    """Return human-readable startup warnings for incomplete or misplaced configuration keys."""
    warnings: list[str] = []
    if not isinstance(cfg, dict):
        return ["Configuration must be a dictionary."]

    misplaced_plugins = [k for k in ("cleaner", "curator", "digest") if k in cfg]
    if misplaced_plugins:
        warnings.append(
            f"Top-level key(s) {misplaced_plugins} are ignored; move them under 'plugins:'."
        )

    if "twilio" in cfg or "whatsapp" in cfg or "telegram" in cfg or "discord" in cfg:
        misplaced_ch = [k for k in ("twilio", "whatsapp", "telegram", "discord") if k in cfg]
        warnings.append(
            f"Top-level key(s) {misplaced_ch} are ignored; configure chat adapters under 'channels:'."
        )

    unknown = sorted(k for k in cfg.keys() if k not in KNOWN_ROOT_KEYS and k not in ("cleaner", "curator", "digest", "twilio", "whatsapp", "telegram", "discord"))
    if unknown:
        warnings.append(f"Unrecognized top-level config key(s): {unknown}")

    plex_cfg = cfg.get("plex") or {}
    if not plex_cfg.get("url") or not plex_cfg.get("token"):
        warnings.append("Plex URL or token is missing ('plex.url' / 'plex.token'); library features will be unavailable.")

    users = cfg.get("users") or []
    if not users:
        warnings.append("No authorized users configured in 'users:'; inbound messages (except /id) will be ignored.")
    else:
        for entry in users:
            if not isinstance(entry, dict) or not str(entry.get("id") or "").strip():
                warnings.append("An entry in 'users:' is missing a valid 'id'.")
                continue
            role = str(entry.get("role") or "user").strip().lower()
            if role not in ("admin", "user"):
                warnings.append(f"User '{entry.get('id')}' has unrecognized role '{role}' (expected 'admin' or 'user').")

    channels_cfg = cfg.get("channels") or {}
    wa = channels_cfg.get("whatsapp") or {}
    tg = channels_cfg.get("telegram") or {}
    dc = channels_cfg.get("discord") or {}
    any_channel = (
        bool(wa.get("enabled") and wa.get("twilio_account_sid") and wa.get("twilio_auth_token") and wa.get("twilio_phone_number"))
        or bool(tg.get("enabled") and tg.get("bot_token"))
        or bool(dc.get("enabled") and dc.get("bot_token"))
    )
    if not any_channel:
        warnings.append("No chat channel is enabled and fully configured under 'channels:'.")

    return warnings
