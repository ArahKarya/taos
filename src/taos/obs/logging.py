"""Logging per profil: file rotating, redaksi rahasia, dan `session_id` dari contextvars.

Redaksi dipasang sebagai filter di setiap handler TAOS, sehingga pesan, argumen, teks exception,
traceback, dan stack info sudah bersih sebelum diformat ke file mana pun.
"""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path

from taos.obs.redaction import (
    REDACTED,
    clear_registered_secrets,
    redact,
    redact_log,
    register_secret,
    registered_secret_count,
)

NO_SESSION = "-"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(session_id)s] %(message)s"

ROOT_LOGGER = "taos"
TRADES_LOGGER = "taos.trades"

_session_id: ContextVar[str] = ContextVar("taos_session_id", default=NO_SESSION)
_installed: list[logging.Handler] = []
# Registri rahasia dan pola redaksi hidup di `taos.obs.redaction` (satu implementasi untuk log,
# prompt/hasil tool, dan dashboard); nama lama tetap diekspor dari sini.
__all__ = [
    "REDACTED", "clear_registered_secrets", "redact", "redact_log", "register_secret",
    "registered_secret_count",
]  # fmt: skip


# --- session context -----------------------------------------------------------------------


def current_session_id() -> str:
    return _session_id.get()


@contextmanager
def session_context(session_id: str) -> Generator[None]:
    token = _session_id.set(session_id)
    try:
        yield
    finally:
        _session_id.reset(token)


# --- filter --------------------------------------------------------------------------------


class SessionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.session_id = _session_id.get()
        return True


class RedactingFilter(logging.Filter):
    """Bekukan pesan menjadi teks tersensor; exception dan stack diformat lalu disensor juga."""

    _formatter = logging.Formatter()

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact_log(_safe_message(record))
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact_log(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_log(record.stack_info)
        return True


def _safe_message(record: logging.LogRecord) -> str:
    try:
        return record.getMessage()
    except (TypeError, ValueError):
        # Argumen tidak cocok dengan format: tetap catat (tersensor), jangan sampai log hilang.
        return f"{record.msg!s} (unformattable args)"


# --- konfigurasi ---------------------------------------------------------------------------


def _file_handler(path: Path, level: int, max_bytes: int, backup_count: int) -> RotatingFileHandler:
    handler = RotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
    )
    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.addFilter(SessionFilter())
    handler.addFilter(RedactingFilter())
    return handler


def configure_logging(
    log_dir: Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
) -> None:
    """Pasang `taos.log` (INFO+), `errors.log` (WARNING+), dan `trades.log` (`taos.trades`)."""
    shutdown_logging()
    # Log bisa memuat detail order dan posisi: hanya pemilik yang boleh membaca.
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    log_dir.chmod(0o700)
    for name in ("taos.log", "errors.log", "trades.log"):
        path = log_dir / name
        path.touch(mode=0o600, exist_ok=True)
        path.chmod(0o600)
    main = _file_handler(log_dir / "taos.log", logging.INFO, max_bytes, backup_count)
    errors = _file_handler(log_dir / "errors.log", logging.WARNING, max_bytes, backup_count)
    trades = _file_handler(log_dir / "trades.log", logging.INFO, max_bytes, backup_count)

    root = logging.getLogger(ROOT_LOGGER)
    root.setLevel(logging.INFO)
    root.addHandler(main)
    root.addHandler(errors)
    logging.getLogger(TRADES_LOGGER).addHandler(trades)
    _installed.extend((main, errors, trades))


def installed_handlers() -> tuple[logging.Handler, ...]:
    return tuple(_installed)


def shutdown_logging() -> None:
    """Lepas dan tutup handler yang dipasang `configure_logging`."""
    for name in (ROOT_LOGGER, TRADES_LOGGER):
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if handler in _installed:
                logger.removeHandler(handler)
    for handler in _installed:
        handler.close()
    _installed.clear()
