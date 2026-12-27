"""Logging helpers: in-memory ring buffer handler shared with the control API."""

from __future__ import annotations

import logging
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

MAX_RING = 1000

# Secrets that must never appear in log lines even if a library includes them.
_SECRET_KEYS = ("password", "passphrase", "pkcs11_pin")


class RingBufferHandler(logging.Handler):
    """Keeps the most recent log records for `sshtm logs` / GET /logs."""

    def __init__(self, maxlen: int = MAX_RING):
        super().__init__()
        self.records: deque[dict[str, Any]] = deque(maxlen=maxlen)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - defensive
            msg = str(record.msg)
        self.records.append(
            {
                "ts": record.created,
                "time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created)),
                "level": record.levelname.lower(),
                "logger": record.name,
                "message": msg,
            }
        )

    def tail(self, n: int = 50, level: str | None = None) -> list[dict[str, Any]]:
        items = list(self.records)
        if level:
            want = getattr(logging, level.upper(), None)
            if want is not None:
                items = [r for r in items if getattr(logging, r["level"].upper(), 0) >= want]
        if n <= 0:
            return []
        return items[-n:]


def configure_logging(level: str = "info", *, log_file: str | Path | None = None, console: bool = True) -> RingBufferHandler:
    """Configure the `sshtm` logger tree; returns the ring handler for API exposure."""
    logger = logging.getLogger("sshtm")
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    logger.propagate = False
    for h in list(logger.handlers):
        logger.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    ring = RingBufferHandler()
    logger.addHandler(ring)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    if log_file:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(path, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    # Keep third-party noise down; asyncssh is chatty at INFO.
    for name in ("asyncssh",):
        lg = logging.getLogger(name)
        lg.setLevel(logging.WARNING)
        lg.propagate = False
    return ring


def read_log_file_tail(path: Path, n: int = 50) -> list[dict[str, Any]]:
    """Fallback for `sshtm logs` when the daemon is not running."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for line in lines[-max(n, 0) :]:
        level = "info"
        low = line.lower()
        for candidate in ("debug", "info", "warning", "error", "critical"):
            if f" {candidate} " in f" {low} ":
                level = candidate
                break
        out.append({"ts": 0.0, "time": "", "level": level, "logger": "sshtm", "message": line})
    return out
