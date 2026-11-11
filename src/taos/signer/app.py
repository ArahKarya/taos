"""`taos signer --profile <p>`: proses signer foreground (unit systemd sendiri).

Urutan start: folder `signer/` privat → config → kunci (izin 600) → log keputusan → socket.
Gagal di langkah mana pun = keluar dengan kode 1 tanpa pernah membuka socket.
"""

import contextlib
import logging
import signal
import stat
import threading
from collections.abc import Callable, Generator
from pathlib import Path
from types import FrameType

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths
from taos.obs.logging import configure_logging, shutdown_logging
from taos.signer.key import SignerKeyError, load_signer_key
from taos.signer.ledger import SignerLedger
from taos.signer.paths import SignerPaths, signer_paths
from taos.signer.server import SignerServer, SignerStartupError
from taos.signer.service import SignerService

_log = logging.getLogger("taos.signer")
Write = Callable[[str], None]


def ensure_private_dir(path: Path) -> None:
    """Buat folder 700; folder yang sudah ada dengan akses group/other ditolak."""
    if not path.exists():
        path.mkdir(mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise SignerStartupError(f"{path} must be a directory")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        raise SignerStartupError(
            f"{path} permissions are {mode:03o}, must be 700; run: chmod 700 {path}"
        )


def run_signer(profile: str, *, write: Write, stop: threading.Event | None = None) -> int:
    stop_event = stop or threading.Event()
    try:
        paths = profile_paths(profile)
        config = load_config(paths.config)
        spaths = signer_paths(paths)
        ensure_private_dir(spaths.root)
        key = load_signer_key(spaths.key)
    except (ProfileError, ConfigError, SignerKeyError, SignerStartupError) as exc:
        write(f"Error: {exc}")
        return 1
    configure_logging(spaths.logs)
    ledger = SignerLedger(spaths.db)
    try:
        service = SignerService(key, config.signer, ledger)
        return _serve(spaths, service, config.signer.request_timeout_s, stop_event, write)
    finally:
        ledger.close()
        shutdown_logging()


def _serve(
    spaths: SignerPaths,
    service: SignerService,
    timeout_s: int,
    stop: threading.Event,
    write: Write,
) -> int:
    server = SignerServer(spaths.socket, service.handle_line, timeout_s=timeout_s)
    try:
        server.start()
    except (SignerStartupError, OSError) as exc:
        write(f"Error: {exc}")
        return 1
    _log.info("signer started for wallet %s", service.pubkey)
    write(f"Signer berjalan. Wallet: {service.pubkey}. Socket: {spaths.socket}")
    try:
        with _stop_on_signals(stop):
            stop.wait()
    finally:
        server.stop()
        _log.info("signer stopped")
    return 0


@contextlib.contextmanager
def _stop_on_signals(stop: threading.Event) -> Generator[None]:
    if threading.current_thread() is not threading.main_thread():
        yield  # test menjalankan signer di thread lain dan memakai `stop` langsung
        return

    def _handler(signum: int, frame: FrameType | None) -> None:
        del signum, frame
        stop.set()

    previous = {sig: signal.signal(sig, _handler) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
