"""Lightweight user configuration store (~/.config/resona/config.json) for UI, ACRCloud, and local library."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

SUPPORTED_LANGS: tuple[str, ...] = (
    "auto",
    "en",
    "zh-CN",
    "zh-TW",
    "ja",
    "ko",
    "fr",
    "de",
    "es",
    "pt",
    "it",
    "ru",
    "vi",
    "id",
    "tr",
)
SUPPORTED_THEMES: tuple[str, ...] = ("auto", "light", "dark")


def get_config_path() -> Path:
    return Path.home() / ".config" / "resona" / "config.json"


def _normalize_host(raw: str) -> str:
    host = raw.strip()
    for prefix in ("https://", "http://"):
        if host.lower().startswith(prefix):
            host = host[len(prefix) :]
    return host.split("/")[0].strip()


def _normalize_dirs(raw_dirs: Any) -> list[str]:
    if not isinstance(raw_dirs, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw_dirs:
        text = str(item or "").strip()
        if not text:
            continue
        resolved = str(Path(text).expanduser().resolve())
        if resolved not in seen:
            seen.add(resolved)
            out.append(resolved)
    return out


def load_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or get_config_path()
    cfg: dict[str, Any] = {
        "lang": "auto",
        "theme": "auto",
        "local_library_dirs": [],
        "acrcloud": {"host": "", "access_key": "", "access_secret": ""},
    }
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if raw.get("lang") in SUPPORTED_LANGS:
                    cfg["lang"] = raw["lang"]
                if raw.get("theme") in SUPPORTED_THEMES:
                    cfg["theme"] = raw["theme"]
                cfg["local_library_dirs"] = _normalize_dirs(raw.get("local_library_dirs"))
                acr = raw.get("acrcloud")
                if isinstance(acr, dict):
                    cfg["acrcloud"] = {
                        "host": _normalize_host(str(acr.get("host") or "")),
                        "access_key": str(acr.get("access_key") or "").strip(),
                        "access_secret": str(acr.get("access_secret") or "").strip(),
                    }
        except Exception:
            pass
    env_lang = os.environ.get("RESONA_LANG", "").strip()
    if env_lang in SUPPORTED_LANGS:
        cfg["lang"] = env_lang
    return cfg


def get_acrcloud_credentials(config_path: Path | None = None) -> tuple[str, str, str]:
    """Return (host, access_key, access_secret) merging env vars over saved config."""
    cfg = load_config(config_path)
    saved = cfg.get("acrcloud") or {}
    host = _normalize_host(os.environ.get("ACRCLOUD_HOST", "").strip() or str(saved.get("host") or ""))
    key = os.environ.get("ACRCLOUD_ACCESS_KEY", "").strip() or str(saved.get("access_key") or "")
    secret = os.environ.get("ACRCLOUD_ACCESS_SECRET", "").strip() or str(saved.get("access_secret") or "")
    return host, key, secret


def acrcloud_is_configured(config_path: Path | None = None) -> bool:
    host, key, secret = get_acrcloud_credentials(config_path)
    return bool(host and key and secret)


def get_local_library_dirs(config_path: Path | None = None) -> list[str]:
    return list(load_config(config_path).get("local_library_dirs") or [])


def default_active_engines(config_path: Path | None = None) -> list[str]:
    """Return default fingerprint engines, auto-enabling ACRCloud whenever credentials are set."""
    engines = ["shazam", "ncm"]
    if acrcloud_is_configured(config_path):
        engines.append("acrcloud")
    return engines


def redact_config_for_api(cfg: dict[str, Any], config_path: Path | None = None) -> dict[str, Any]:
    """Return UI/API-safe config view without exposing ACRCloud secret tokens.

    WHY: GET /api/v1/config is readable by the Web UI on boot; never echo access_secret back over HTTP.
    """
    host, key, secret = get_acrcloud_credentials(config_path)
    env_override = bool(
        os.environ.get("ACRCLOUD_HOST")
        or os.environ.get("ACRCLOUD_ACCESS_KEY")
        or os.environ.get("ACRCLOUD_ACCESS_SECRET")
    )
    return {
        "lang": cfg.get("lang", "auto"),
        "theme": cfg.get("theme", "auto"),
        "local_library_dirs": list(cfg.get("local_library_dirs") or []),
        "acrcloud": {
            "configured": bool(host and key and secret),
            "host": host,
            "has_key": bool(key),
            "has_secret": bool(secret),
            "via_env": env_override,
        },
    }


def save_config(updates: dict[str, Any], config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or get_config_path()
    cfg = load_config(path)
    if "lang" in updates and updates["lang"] is not None:
        lang = str(updates["lang"]).strip()
        if lang not in SUPPORTED_LANGS:
            raise ValueError(f"Unsupported lang {lang!r}. Choose from: {', '.join(SUPPORTED_LANGS)}")
        cfg["lang"] = lang
    if "theme" in updates and updates["theme"] is not None:
        theme = str(updates["theme"]).strip()
        if theme not in SUPPORTED_THEMES:
            raise ValueError(f"Unsupported theme {theme!r}. Choose from: {', '.join(SUPPORTED_THEMES)}")
        cfg["theme"] = theme
    if "local_library_dirs" in updates and updates["local_library_dirs"] is not None:
        cfg["local_library_dirs"] = _normalize_dirs(updates["local_library_dirs"])
    if updates.get("clear_acrcloud"):
        cfg["acrcloud"] = {"host": "", "access_key": "", "access_secret": ""}
    elif "acrcloud" in updates and isinstance(updates["acrcloud"], dict):
        cur = dict(cfg.get("acrcloud") or {"host": "", "access_key": "", "access_secret": ""})
        upd = updates["acrcloud"]
        if upd.get("host") is not None:
            cur["host"] = _normalize_host(str(upd["host"]))
        if upd.get("access_key") is not None:
            cur["access_key"] = str(upd["access_key"]).strip()
        if upd.get("access_secret") is not None:
            cur["access_secret"] = str(upd["access_secret"]).strip()
        cfg["acrcloud"] = cur

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return cfg
