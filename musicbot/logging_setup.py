"""Logging to a rotating file. Never diagnose this bot from stdout."""
from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

FORMAT = "%(asctime)s %(levelname)-7s %(name)s: %(message)s"


def setup_logging(log_dir: Path, level: int = logging.INFO) -> logging.Logger:
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / "musicbot.log"

    root = logging.getLogger()
    root.setLevel(level)
    for handler in list(root.handlers):
        root.removeHandler(handler)

    file_handler = RotatingFileHandler(
        path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(logging.Formatter(FORMAT))
    root.addHandler(file_handler)

    console = logging.StreamHandler()
    console.setFormatter(logging.Formatter(FORMAT))
    console.setLevel(logging.WARNING)
    root.addHandler(console)

    logging.getLogger("discord").setLevel(logging.WARNING)
    # MUSICBOT_DEBUG=1 turns on the voice/DAVE handshake trace.
    import os as _os
    if _os.environ.get("MUSICBOT_DEBUG") == "1":
        for name in ("discord.voice_state", "discord.voice_client", "discord.gateway"):
            logging.getLogger(name).setLevel(logging.DEBUG)
        log_level = logging.DEBUG
    else:
        log_level = logging.INFO
    root.setLevel(log_level)
    file_handler.setLevel(log_level)
    logging.getLogger("urllib3").setLevel(logging.WARNING)

    log = logging.getLogger("musicbot")
    log.info("logging to %s", path)
    return log
