import logging
from collections.abc import Iterator
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from taos.obs import logging as obs_logging

FAKE_SECRET = "sk-fake-THIS-MUST-NEVER-LEAK-42"
LOG_FILES = ("taos.log", "errors.log", "trades.log")


@pytest.fixture
def log_dir(tmp_path: Path) -> Iterator[Path]:
    obs_logging.clear_registered_secrets()
    directory = tmp_path / "logs"
    obs_logging.configure_logging(directory)
    yield directory
    obs_logging.shutdown_logging()
    obs_logging.clear_registered_secrets()


def _read_all(directory: Path) -> dict[str, str]:
    for handler in obs_logging.installed_handlers():
        handler.flush()
    return {name: (directory / name).read_text(encoding="utf-8") for name in LOG_FILES}


def test_three_rotating_files_are_created(log_dir: Path) -> None:
    handlers = obs_logging.installed_handlers()

    files = {Path(h.baseFilename).name for h in handlers if isinstance(h, RotatingFileHandler)}
    assert files == set(LOG_FILES)
    for handler in handlers:
        assert isinstance(handler, RotatingFileHandler)
        assert handler.maxBytes == 10 * 1024 * 1024
        assert handler.backupCount == 5
    assert all((log_dir / name).exists() for name in LOG_FILES)


def test_levels_and_routing(log_dir: Path) -> None:
    logging.getLogger("taos.core").debug("debug-line")
    logging.getLogger("taos.core").info("info-line")
    logging.getLogger("taos.core").warning("warning-line")
    logging.getLogger("taos.trades").info("trade-line")

    logs = _read_all(log_dir)

    assert "debug-line" not in logs["taos.log"]
    assert "info-line" in logs["taos.log"]
    assert "warning-line" in logs["taos.log"]
    assert "info-line" not in logs["errors.log"]
    assert "warning-line" in logs["errors.log"]
    assert "trade-line" in logs["trades.log"]
    assert "info-line" not in logs["trades.log"]


def test_registered_secret_never_reaches_any_log_file(log_dir: Path) -> None:
    obs_logging.register_secret(FAKE_SECRET)
    log = logging.getLogger("taos.core")
    trades = logging.getLogger("taos.trades")

    log.warning("in message %s", FAKE_SECRET)
    log.warning("in args: %s / %r", FAKE_SECRET, {"key": FAKE_SECRET})
    log.error(f"in f-string {FAKE_SECRET}")
    trades.info("trade with key=%s", FAKE_SECRET)
    try:
        raise RuntimeError(f"boom with {FAKE_SECRET}")
    except RuntimeError:
        log.exception("handled failure")
        trades.exception("trade failure")
    try:
        try:
            raise ValueError(FAKE_SECRET)
        except ValueError as inner:
            raise RuntimeError("outer") from inner
    except RuntimeError:
        log.exception("chained failure")
    log.warning("with stack", stack_info=True, extra={"note": FAKE_SECRET})

    logs = _read_all(log_dir)

    for name, content in logs.items():
        assert FAKE_SECRET not in content, f"secret leaked into {name}"
    assert obs_logging.REDACTED in logs["taos.log"]
    assert obs_logging.REDACTED in logs["errors.log"]
    assert obs_logging.REDACTED in logs["trades.log"]
    assert "Traceback" in logs["errors.log"]


def test_pattern_secrets_are_redacted_in_files(log_dir: Path) -> None:
    hex_key = "cd" * 32
    logging.getLogger("taos.core").warning(
        "pk=%s auth=Bearer tok.en-123 url=https://u:p4ss@host/x", hex_key
    )

    logs = _read_all(log_dir)

    assert hex_key not in logs["errors.log"]
    assert "tok.en-123" not in logs["errors.log"]
    assert "p4ss" not in logs["errors.log"]


def test_session_id_is_added_from_context(log_dir: Path) -> None:
    log = logging.getLogger("taos.core")

    log.info("outside")
    with obs_logging.session_context("sess-abc"):
        log.info("inside")
        assert obs_logging.current_session_id() == "sess-abc"
    log.info("after")

    lines = _read_all(log_dir)["taos.log"].splitlines()
    by_message = {line.rsplit(" ", 1)[-1]: line for line in lines}
    assert "[sess-abc]" in by_message["inside"]
    assert "[-]" in by_message["outside"]
    assert "[-]" in by_message["after"]


def test_unformattable_message_does_not_break_logging(log_dir: Path) -> None:
    obs_logging.register_secret(FAKE_SECRET)

    logging.getLogger("taos.core").warning("two %s %s", FAKE_SECRET)  # noqa: PLE1206 - sengaja salah

    content = _read_all(log_dir)["errors.log"]
    assert FAKE_SECRET not in content
    assert "two" in content


def test_configure_twice_does_not_duplicate_handlers(log_dir: Path) -> None:
    obs_logging.configure_logging(log_dir)
    logging.getLogger("taos.core").info("once")

    content = _read_all(log_dir)["taos.log"]
    assert content.count("once") == 1
    assert len(obs_logging.installed_handlers()) == 3


def test_rotation_happens_at_max_bytes(tmp_path: Path) -> None:
    directory = tmp_path / "logs"
    obs_logging.configure_logging(directory, max_bytes=200, backup_count=2)
    try:
        for i in range(50):
            logging.getLogger("taos.core").info("line number %03d padding padding", i)
    finally:
        obs_logging.shutdown_logging()

    assert (directory / "taos.log.1").exists()
    assert (directory / "taos.log.2").exists()
    assert not (directory / "taos.log.3").exists()


def test_new_log_dir_and_files_are_private(tmp_path: Path) -> None:
    directory = tmp_path / "fresh" / "logs"
    obs_logging.configure_logging(directory)
    try:
        logging.getLogger("taos.core").warning("x")
    finally:
        obs_logging.shutdown_logging()

    assert directory.stat().st_mode & 0o777 == 0o700
    for name in LOG_FILES:
        assert (directory / name).stat().st_mode & 0o077 == 0, name
