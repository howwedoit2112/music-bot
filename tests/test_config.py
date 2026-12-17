import json
from pathlib import Path
import pytest
from musicbot.config import load_config, ConfigError


def make(tmp_path: Path, **over):
    cfg = {"discord_token": "tok", "music_dir": "//192.168.50.28/Media/Music",
           "cache_cap_gb": 50, "qobuz": {"app_id": "798273057", "user_auth_token": "u",
           "user_agent": "UA", "format_id": 7, "signing_secret": "s"}}
    cfg.update(over)
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    return tmp_path


def test_loads_and_creates_dirs(tmp_path):
    cfg = load_config(make(tmp_path))
    assert cfg.cache_dir.is_dir() and cfg.data_dir.is_dir() and cfg.log_dir.is_dir()
    assert cfg.local_dir == tmp_path.resolve() / "local"
    assert cfg.qobuz.format_id == 7
    assert cfg.nas_upload is True


def test_nas_upload_can_be_disabled(tmp_path):
    assert load_config(make(tmp_path, nas_upload=False)).nas_upload is False


def test_missing_token_raises_with_key_name(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"music_dir": "x"}))
    with pytest.raises(ConfigError, match="discord_token"):
        load_config(tmp_path)


def test_token_txt_fallback(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({"music_dir": "x"}))
    (tmp_path / "token.txt").write_text("abc\n")
    (tmp_path / "qobuz.json").write_text(json.dumps(
        {"app_id": "1", "user_auth_token": "u", "signing_secret": "s"}))
    assert load_config(tmp_path).discord_token == "abc"
