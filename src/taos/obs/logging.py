"""Logging per profil: file rotating, redaksi rahasia, dan `session_id` dari contextvars.

Redaksi dipasang sebagai filter di setiap handler TAOS, sehingga pesan, argumen, teks exception,
traceback, dan stack info sudah bersih sebelum diformat ke file mana pun.
"""

import logging
import re
import threading
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path

REDACTED = "***"
NO_SESSION = "-"
DEFAULT_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_BACKUP_COUNT = 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s [%(session_id)s] %(message)s"

ROOT_LOGGER = "taos"
TRADES_LOGGER = "taos.trades"

_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Kredensial di userinfo URL: scheme://user:pass@host -> scheme://***@host
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^/\s@]+@"), rf"\1{REDACTED}@"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=\-]+"), rf"\1 {REDACTED}"),
    # Hex 64 (private key) sudah tercakup pola alfanumerik, tetapi dicantumkan agar niatnya jelas.
    (re.compile(r"\b[0-9a-fA-F]{64}\b"), REDACTED),
    (re.compile(r"\b[A-Za-z0-9]{32,}\b"), REDACTED),
    # B58: token Telegram di path (`/bot123:ABC.../`) dan nilai rahasia di query URL.
    (re.compile(r"(?i)/bot\d+:[A-Za-z0-9_\-]+"), f"/bot{REDACTED}"),
    (re.compile(r"(?i)([?&](?:token|key|secret|signature|password|api_?key)=)[^&\s\"']+"),
     rf"\1{REDACTED}"),
    # Token dengan `_`/`-` (mis. token_urlsafe): >= 32 karakter, memuat huruf dan angka.
    # UUID kanonik (id sesi/order) bukan rahasia dan tidak disensor.
    (re.compile(r"(?<![A-Za-z0-9_\-])(?![0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
                r"-[0-9a-fA-F]{12}(?![A-Za-z0-9_\-]))(?=[A-Za-z0-9_\-]*\d)(?=[A-Za-z0-9_\-]*[A-Za-z])"
                r"[A-Za-z0-9_\-]{32,}(?![A-Za-z0-9_\-])"), REDACTED),
)  # fmt: skip

_session_id: ContextVar[str] = ContextVar("taos_session_id", default=NO_SESSION)
_secrets_lock = threading.Lock()
_secrets: frozenset[str] = frozenset()
_installed: list[logging.Handler] = []


# --- registri rahasia ----------------------------------------------------------------------


def register_secret(value: str) -> None:
    """Daftarkan nilai rahasia agar disensor di semua log. Nilai kosong diabaikan."""
    global _secrets  # noqa: PLW0603 - registri proses tunggal, diganti utuh (bukan dimutasi)
    if not value:
        return
    with _secrets_lock:
        _secrets = _secrets | {value}


def clear_registered_secrets() -> None:
    global _secrets  # noqa: PLW0603
    with _secrets_lock:
        _secrets = frozenset()


def registered_secret_count() -> int:
    return len(_secrets)


def redact(text: str) -> str:
    """Ganti rahasia terdaftar lalu pola umum dengan `***`."""
    # Terpanjang dulu agar rahasia yang merupakan prefiks rahasia lain tidak menyisakan ekor.
    for secret in sorted(_secrets, key=len, reverse=True):
        text = text.replace(secret, REDACTED)
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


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
        record.msg = redact(_safe_message(record))
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = self._formatter.formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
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
