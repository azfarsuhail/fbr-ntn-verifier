"""Rotating log file plus a reader for the in-app live log page."""
import logging
import re
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path

import config

FORMAT = "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
_ENTRY_START = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| (\w+)")
LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _not_client_disconnect(record: logging.LogRecord) -> bool:
    """Windows' asyncio logs an ERROR with traceback whenever a browser tab drops its connection. It is harmless and
    would bury real errors on the Logs page, so it is dropped; other asyncio errors are kept."""
    exc = record.exc_info[1] if record.exc_info else None
    return not (record.name == "asyncio" and isinstance(exc, ConnectionResetError))


def setup_logging(path: Path = config.LOG_PATH, level: str = config.LOG_LEVEL) -> None:
    """Idempotent: Streamlit re-executes app.py on every interaction."""
    root = logging.getLogger()
    if any(getattr(h, "fbr_handler", False) for h in root.handlers):
        return
    handler = RotatingFileHandler(path, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.fbr_handler = True
    handler.setFormatter(logging.Formatter(FORMAT, "%Y-%m-%d %H:%M:%S"))
    handler.addFilter(_not_client_disconnect)
    root.addHandler(handler)
    root.setLevel(level)
    for noisy in ("urllib3", "watchdog", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


@dataclass
class Entry:
    level: str
    text: str  # first line plus any traceback lines that follow it


def tail_entries(path: Path = config.LOG_PATH, max_bytes: int = 512_000) -> list[Entry]:
    """Last part of the log grouped into entries, so a traceback stays with the error that produced it."""
    if not path.exists():
        return []
    with open(path, "rb") as f:
        f.seek(max(path.stat().st_size - max_bytes, 0))
        lines = f.read().decode("utf-8", errors="replace").splitlines()
    entries: list[Entry] = []
    for line in lines:
        m = _ENTRY_START.match(line)
        if m:
            entries.append(Entry(m.group(1), line))
        elif entries:
            entries[-1].text += "\n" + line
    return entries


def at_least(entries: list[Entry], level: str) -> list[Entry]:
    floor = LEVELS.index(level)
    return [e for e in entries if e.level in LEVELS and LEVELS.index(e.level) >= floor]
