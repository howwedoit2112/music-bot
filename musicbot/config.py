"""Configuration loading for the music bot.

Two files on disk:
  config.json  - non-secret settings, may inline a ``qobuz`` block for tests
  qobuz.json   - Qobuz account credentials (never committed)
The Discord token may live in config.json OR in a sibling ``token.txt``.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    """Raised when a required configuration value is missing."""


@dataclass(frozen=True)
class QobuzCreds:
    app_id: str
    user_auth_token: str
    signing_secret: str
    user_agent: str
    format_id: int


@dataclass(frozen=True)
class Config:
    root: Path
    music_dir: Path
    cache_dir: Path
    data_dir: Path
    local_dir: Path
    log_dir: Path
    discord_token: str
    cache_cap_gb: int
    qobuz: QobuzCreds
    nas_upload: bool = True


def _need(mapping: dict, key: str, where: str) -> str:
    value = mapping.get(key)
    if value in (None, ""):
        raise ConfigError(f"{where}: missing {key}")
    return str(value)


def _read_json(path: Path) -> dict:
    if not path.exists():
        raise ConfigError(f"{path}: not found")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"{path}: invalid JSON ({exc})") from exc


def _load_creds(root: Path, config_json: dict) -> QobuzCreds:
    block = config_json.get("qobuz")
    if not isinstance(block, dict):
        block = _read_json(root / "qobuz.json")
    return QobuzCreds(
        app_id=_need(block, "app_id", "qobuz.json"),
        user_auth_token=_need(block, "user_auth_token", "qobuz.json"),
        signing_secret=_need(block, "signing_secret", "qobuz.json"),
        user_agent=str(block.get("user_agent") or "Mozilla/5.0"),
        format_id=int(block.get("format_id") or 7),
    )


def load_config(root: Path) -> Config:
    """Load configuration from ``root`` and make sure runtime dirs exist."""
    root = Path(root)
    config_json = _read_json(root / "config.json")

    token = str(config_json.get("discord_token") or "").strip()
    if not token:
        token_file = root / "token.txt"
        if token_file.exists():
            token = token_file.read_text(encoding="utf-8").strip()
    if not token:
        raise ConfigError("config.json: missing discord_token")

    music_dir = Path(_need(config_json, "music_dir", "config.json"))

    cache_dir = root / "cache"
    data_dir = root / "data"
    local_dir = Path(str(config_json.get("local_dir") or (root / "local")))
    log_dir = root / "logs"
    for directory in (cache_dir, data_dir, local_dir, log_dir):
        directory.mkdir(parents=True, exist_ok=True)

    return Config(
        root=root,
        music_dir=music_dir,
        cache_dir=cache_dir,
        data_dir=data_dir,
        local_dir=local_dir,
        log_dir=log_dir,
        discord_token=token,
        cache_cap_gb=int(config_json.get("cache_cap_gb") or 50),
        qobuz=_load_creds(root, config_json),
        nas_upload=bool(config_json.get("nas_upload", True)),
    )
