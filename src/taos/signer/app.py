"""`taos signer --profile <p>`: proses signer foreground (unit systemd sendiri).

Urutan start: folder `signer/` privat → config → kunci (izin 600) → log keputusan → socket.
Gagal di langkah mana pun = keluar dengan kode 1 tanpa pernah membuka socket.
"""

import contextlib
import logging
import os
import signal
import stat
import threading
from collections.abc import Callable, Generator
from pathlib import Path
from types import FrameType

from taos.config.loader import ConfigError, load_config
from taos.config.profile import ProfileError, profile_paths
from taos.config.signer_schema import SignerConfig
from taos.obs.logging import configure_logging, shutdown_logging
from taos.signer.alt import LookupTables, RpcLookupTables
from taos.signer.hardening import harden_process
from taos.signer.key import SignerKeyError, load_signer_key
from taos.signer.ledger import SignerLedger
from taos.signer.paths import SignerPaths, signer_paths
from taos.signer.quotes import JupiterReferenceQuotes, ReferenceQuotes
from taos.signer.server import SignerServer, SignerStartupError
from taos.signer.service import SignerService

_log = logging.getLogger("taos.signer")
Write = Callable[[str], None]


def ensure_private_dir(path: Path, *, group_access: bool = False) -> None:
    """Folder signer milik user ini: 700, atau 750 di mode user khusus (grup agent boleh masuk
    untuk mencapai socket; kunci tetap 600 sehingga grup tidak bisa membacanya)."""
    if not path.exists():
        path.mkdir(mode=0o700)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise SignerStartupError(f"{path} must be a directory")
    if info.st_uid != os.geteuid():
        raise SignerStartupError(f"{path} is owned by another user")
    mode = stat.S_IMODE(info.st_mode)
    forbidden = 0o027 if group_access else 0o077
    if mode & forbidden:
        wanted = "750" if group_access else "700"
        raise SignerStartupError(
            f"{path} permissions are {mode:03o}, must be {wanted}; run: chmod {wanted} {path}"
        )


def run_signer(
    profile: str,
    *,
    write: Write,
    stop: threading.Event | None = None,
    quotes: ReferenceQuotes | None = None,
    tables: LookupTables | None = None,
) -> int:
    """`quotes`/`tables` hanya untuk test (tanpa jaringan); default dari config signer."""
    stop_event = stop or threading.Event()
    try:
        harden_process()
        paths = profile_paths(profile)
        config = load_config(paths.config).signer
        spaths = signer_paths(paths)
        ensure_private_dir(spaths.root, group_access=_group_access(config))
        key = load_signer_key(spaths.key)
    except (ProfileError, ConfigError, SignerKeyError, SignerStartupError, OSError) as exc:
        write(f"Error: {exc}")
        return 1
    configure_logging(spaths.logs)
    ledger = SignerLedger(spaths.db)
    jupiter = JupiterReferenceQuotes(config.quote_url, timeout_s=config.quote_timeout_s)
    rpc = RpcLookupTables(config.rpc_url, timeout_s=config.rpc_timeout_s)
    try:
        service = SignerService(key, config, ledger, quotes=quotes or jupiter, tables=tables or rpc)
        return _serve(spaths, service, config, stop_event, write)
    finally:
        rpc.close()
        jupiter.close()
        ledger.close()
        shutdown_logging()


def _group_access(config: SignerConfig) -> bool:
    return any(uid != os.geteuid() for uid in config.allowed_peer_uids)


def _serve(
    spaths: SignerPaths,
    service: SignerService,
    config: SignerConfig,
    stop: threading.Event,
    write: Write,
) -> int:
    server = SignerServer(
        spaths.socket,
        service.handle_line,
        timeout_s=config.request_timeout_s,
        allowed_uids=frozenset(config.allowed_peer_uids or (os.geteuid(),)),
        allow_unverified=config.allow_unverified_peer,
        group_access=_group_access(config),
    )
    try:
        server.start()
    except (SignerStartupError, OSError) as exc:
        write(f"Error: {exc}")
        return 1
    mode = "user khusus" if _group_access(config) else "user yang sama (lemah)"
    _log.info("signer started for wallet %s (%s)", service.pubkey, mode)
    write(f"Signer berjalan ({mode}). Wallet: {service.pubkey}. Socket: {spaths.socket}")
    if not config.allow_swap:
        write("Swap dinonaktifkan (signer.allow_swap: false); hanya transfer_self.")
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
