"""Peluncuran Chromium yang ramah Pi (B65 §0.5, §2).

- Satu browser per proses TAOS (`browser_slot`), profil sementara baru per sesi yang dihapus
  sesudahnya, HOME dialihkan ke profil itu (R18), prioritas diturunkan (`nice`).
- CDP lewat `--remote-debugging-pipe`: fd 3 = perintah, fd 4 = balasan. Tidak ada port TCP.
  Pemetaan fd dilakukan trampolin Python kecil (dup2 lalu exec) agar tidak perlu `preexec_fn`
  (tidak aman di proses ber-thread) dan tidak bergantung pada shell yang hanya kenal fd 0-9.
- Browser berjalan di grup proses baru; `stop` membunuh SELURUH grup (renderer, GPU, utilitas),
  menunggu grup kosong dengan batas waktu, lalu menghapus profil.
"""

import contextlib
import fcntl
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Generator, Sequence
from dataclasses import dataclass
from pathlib import Path

from taos.research.browser.cdp import PipeTransport
from taos.research.errors import ResearchError

_log = logging.getLogger("taos.research.browser")
NICE = 10
_KILL_WAIT_S = 3.0
_SLOT = threading.Lock()
_NAMES = ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
_MAC_PATHS = (
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)
# Trampolin: petakan fd pipe ke 3/4, turunkan prioritas, lalu exec browser (pid tetap sama).
_TRAMPOLINE = (
    "import os,sys\n"
    "r,w,n=int(sys.argv[1]),int(sys.argv[2]),int(sys.argv[3])\n"
    "os.dup2(r,3)\nos.dup2(w,4)\nos.close(r)\nos.close(w)\n"
    "n and os.nice(n)\n"
    "os.execv(sys.argv[4],sys.argv[4:])\n"
)


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_chromium(
    configured: str | None,
    *,
    which: Callable[[str], str | None] = shutil.which,
    extra_paths: Sequence[str] = _MAC_PATHS,
) -> str | None:
    if configured is not None:
        return configured if _executable(configured) else None
    for name in _NAMES:
        found = which(name)
        if found:
            return found
    return next((p for p in extra_paths if _executable(p)), None)


# Fitur yang membuka koneksi sendiri (prediksi/prefetch DNS, QUIC-like transport, DoH yang
# melewati resolver kita, Cast, layanan Google). Satu flag gabungan: Chromium hanya membaca
# kemunculan `--disable-features` yang terakhir.
DISABLED_FEATURES = (
    "NetworkPrediction", "WebTransport", "DnsOverHttps", "MediaRouter", "OptimizationHints",
    "Translate",
)  # fmt: skip
# Chromium tidak boleh me-resolve nama sendiri: semua nama pergi ke proxy egress (proxy HTTP
# menerima nama tujuan), loopback dikecualikan agar proxy di 127.0.0.1 tetap terjangkau.
HOST_RESOLVER_RULES = "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"
_FEATURES_FLAG = "--disable-features="


def chromium_args(
    profile_dir: Path,
    *,
    no_sandbox: bool,
    proxy_port: int | None = None,
    extra: Sequence[str] = (),
) -> list[str]:
    args = [
        "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={profile_dir}",
        "--no-first-run", "--no-default-browser-check", "--disable-gpu", "--disable-extensions",
        "--disable-background-networking", "--disable-sync", "--mute-audio",
        "--disable-component-update", "--disable-default-apps", "--disable-dev-shm-usage",
        "--password-store=basic", "--use-mock-keychain", "--window-size=1280,900",
        HOST_RESOLVER_RULES, "--disable-quic", "--no-pings", "--disable-domain-reliability",
        "--disable-client-side-phishing-detection", "--disable-breakpad",
        "--disable-print-preview", "--disable-notifications", "--no-service-autorun",
        # WebRTC tidak lewat domain Fetch maupun proxy HTTP untuk UDP: matikan UDP tanpa proxy.
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    ]  # fmt: skip
    if proxy_port is not None:
        # Semua koneksi (juga ke loopback: `<-loopback>` mencabut bypass bawaan) lewat proxy
        # egress yang me-resolve dan memeriksa alamat sendiri.
        args += [f"--proxy-server=http://127.0.0.1:{proxy_port}", "--proxy-bypass-list=<-loopback>"]
    if no_sandbox:
        args.append("--no-sandbox")
    return _merge_features([*args, *extra])


def _merge_features(args: list[str]) -> list[str]:
    """Semua `--disable-features=` (milik kita + tambahan) menjadi SATU flag, tanpa duplikat."""
    features = list(DISABLED_FEATURES)
    for arg in args:
        if arg.startswith(_FEATURES_FLAG):
            features += [f for f in arg.removeprefix(_FEATURES_FLAG).split(",") if f]
    kept = [a for a in args if not a.startswith(_FEATURES_FLAG)]
    return [*kept, _FEATURES_FLAG + ",".join(dict.fromkeys(features))]


def sandbox_unavailable() -> bool:
    """Chromium menolak sandbox saat berjalan sebagai root di Linux (mis. kontainer)."""
    return sys.platform.startswith("linux") and os.geteuid() == 0


def _high(fd: int) -> int:
    """Pindahkan fd ke nomor >= 5 agar dup2 ke 3/4 di anak tidak menimpa ujung lainnya."""
    moved = fcntl.fcntl(fd, fcntl.F_DUPFD_CLOEXEC, 5)
    os.close(fd)
    return moved


@dataclass
class BrowserProcess:
    process: subprocess.Popen[bytes]
    transport: PipeTransport
    profile_dir: Path
    stopped: bool = False

    @property
    def pid(self) -> int:
        return self.process.pid

    @classmethod
    def start(
        cls,
        binary: str,
        *,
        extra_args: Sequence[str] = (),
        nice: bool = True,
        proxy_port: int | None = None,
    ) -> "BrowserProcess":
        if not _executable(binary):
            raise ResearchError("setup_required", "chromium not found or not executable")
        no_sandbox = sandbox_unavailable()
        if no_sandbox:
            _log.warning("chromium sandbox unavailable (running as root): using --no-sandbox")
        profile = Path(tempfile.mkdtemp(prefix="taos-browser-"))
        try:
            args = chromium_args(
                profile, no_sandbox=no_sandbox, proxy_port=proxy_port, extra=extra_args
            )
            return cls._spawn(binary, profile, args, nice)
        except BaseException:
            shutil.rmtree(profile, ignore_errors=True)
            raise

    @classmethod
    def _spawn(cls, binary: str, profile: Path, args: list[str], nice: bool) -> "BrowserProcess":
        cmd_r, cmd_w = os.pipe()
        resp_r, resp_w = os.pipe()
        child_in, child_out = _high(cmd_r), _high(resp_w)
        argv = [sys.executable, "-I", "-S", "-c", _TRAMPOLINE, str(child_in), str(child_out),
                str(NICE if nice else 0), binary, *args]  # fmt: skip
        try:
            process = subprocess.Popen(  # noqa: S603 - argv tetap, tanpa shell
                argv, pass_fds=(child_in, child_out), stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=profile,
                env=_env(profile), process_group=0,
            )  # fmt: skip
        except OSError:
            for fd in (cmd_w, resp_r):
                os.close(fd)
            raise ResearchError("setup_required", "chromium could not be started") from None
        finally:
            os.close(child_in)
            os.close(child_out)
        return cls(process, PipeTransport(resp_r, cmd_w), profile)

    def stop(self) -> None:
        """Bunuh seluruh grup proses, tunggu kosong (dibatasi), lalu hapus profil. Idempoten."""
        if self.stopped:
            return
        self.stopped = True
        self.transport.close()
        # Setelah ESRCH grup sudah kosong dan pemimpinnya dipanen: pgid itu bisa dipakai ulang
        # proses lain, jadi tidak ada sinyal kedua (review R2 L4).
        try:
            os.killpg(self.pid, signal.SIGKILL)
            group_alive = True
        except (ProcessLookupError, PermissionError):
            group_alive = False
        with contextlib.suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=_KILL_WAIT_S)
        if group_alive:
            _wait_group_gone(self.pid)
        _remove(self.profile_dir)


def _env(profile: Path) -> dict[str, str]:
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(profile),
        "TMPDIR": str(profile),
        "XDG_CONFIG_HOME": str(profile / ".config"),
        "XDG_CACHE_HOME": str(profile / ".cache"),
        "LANG": "C.UTF-8",
    }


def _wait_group_gone(pgid: int) -> None:
    end = time.monotonic() + _KILL_WAIT_S
    while time.monotonic() < end:
        try:
            os.killpg(pgid, signal.SIGKILL)  # anggota yang masih ada ikut dibunuh lagi
        except (ProcessLookupError, PermissionError):
            return
        time.sleep(0.05)
    _log.warning("browser process group %s did not exit in time", pgid)


def _remove(profile: Path) -> None:
    for _ in range(20):  # proses yang sekarat masih bisa menulis sebentar
        shutil.rmtree(profile, ignore_errors=True)
        if not profile.exists():
            return
        time.sleep(0.05)
    _log.warning("could not delete browser profile %s", profile)


@contextlib.contextmanager
def browser_slot() -> Generator[None]:
    """Satu browser per proses: panggilan kedua yang bersamaan langsung `busy`."""
    if not _SLOT.acquire(blocking=False):
        raise ResearchError("busy", "a browser session is already running; try later")
    try:
        yield
    finally:
        _SLOT.release()
