"""Cek gladi kanal browser (B65): satu sesi Chromium di sandbox yang sama dengan `taos-run@`.

Properti sandbox DISALIN dari /etc/systemd/system/taos-run@.service (bagian [Service], kecuali
baris Exec/Restart/Type/Kill/Timeout), lalu dipakai `systemd-run --wait --pipe`. Jadi bila unit
diperketat atau dilonggarkan, cek ini ikut berubah.

Halaman palsu disajikan dari netns `tailnet-client` di 192.168.77.2 (alamat NON-loopback, bukan
publik). Sesi hanya boleh menjangkau SATU titik akhir itu lewat izin test di browser_session.py;
server "sink" di port lain alamat yang sama tidak boleh menerima apa pun.
"""

import json
import subprocess
import time
from pathlib import Path

from rh_common import HERE, OUTSIDER, PY, guarded, sh

UNIT = Path("/etc/systemd/system/taos-run@.service")
PAGE_DIR = Path("/run/taos-rehearsal-page")
PAGE_PORT, SINK_PORT = 8088, 8089
_SKIP = ("Type", "ExecStart", "ExecStartPre", "ExecStop", "Restart", "RestartSec",
         "RestartForceExitStatus", "KillSignal", "TimeoutStopSec")  # fmt: skip
PAGE = f"""<!doctype html><title>Rehearsal page</title><p id="late">waiting</p>
<script>
window.addEventListener('load', () => {{
  document.getElementById('late').textContent = 'rendered-by-javascript';
  document.body.insertAdjacentHTML('beforeend',
    '<img src="http://{OUTSIDER}:{SINK_PORT}/pixel.png">');
  try {{ new WebSocket('ws://{OUTSIDER}:{SINK_PORT}/socket'); }} catch (e) {{}}
  try {{ new WebSocket('ws://127.0.0.1:{SINK_PORT}/socket'); }} catch (e) {{}}
}});
</script>"""


def unit_properties() -> list[str]:
    props: list[str] = []
    section = ""
    for raw in UNIT.read_text().splitlines():
        line = raw.strip()
        if line.startswith("["):
            section = line
            continue
        if section != "[Service]" or not line or line.startswith("#") or "=" not in line:
            continue
        key = line.split("=", 1)[0]
        if key not in _SKIP:
            props += ["-p", line]
    return props


def _serve(port: int, log: Path) -> subprocess.Popen[bytes]:
    handle = log.open("wb")
    return subprocess.Popen(  # noqa: S603 - perintah tetap milik gladi (root di container)
        ["/usr/sbin/ip", "netns", "exec", "tailnet-client", "/usr/bin/python3", "-m",
         "http.server", str(port), "--bind", OUTSIDER, "--directory", str(PAGE_DIR)],
        stdout=handle, stderr=handle,
    )  # fmt: skip


def _wait_up(port: int) -> None:
    for _ in range(50):
        if sh(["curl", "-sf", "-o", "/dev/null", f"http://{OUTSIDER}:{port}/"]).returncode == 0:
            return
        time.sleep(0.1)
    raise RuntimeError(f"fake page server on {OUTSIDER}:{port} did not start")


def _session() -> dict[str, object]:
    url = f"http://{OUTSIDER}:{PAGE_PORT}/index.html"
    cmd = ["systemd-run", "--wait", "--pipe", "--quiet", "--collect", *unit_properties(),
           PY, str(HERE / "browser_session.py"), url, OUTSIDER, str(PAGE_PORT)]  # fmt: skip
    done = sh(cmd, timeout=240)
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if not lines:
        raise RuntimeError(f"no result (exit {done.returncode}): {done.stderr[-600:]}")
    return json.loads(lines[-1])


def run() -> None:
    PAGE_DIR.mkdir(parents=True, exist_ok=True)
    (PAGE_DIR / "index.html").write_text(PAGE)
    sink_log = Path("/var/log/taos-rehearsal/browser-sink.log")
    sink_log.parent.mkdir(parents=True, exist_ok=True)
    page = _serve(PAGE_PORT, Path("/var/log/taos-rehearsal/browser-page.log"))
    sink = _serve(SINK_PORT, sink_log)
    result: dict[str, object] = {}
    try:
        _wait_up(PAGE_PORT)
        _wait_up(SINK_PORT)
        sink_log.write_bytes(b"")  # buang catatan cek kesiapan di atas
        result = _session()
    except Exception as exc:  # dilaporkan sebagai FAIL di bawah
        result = {"error": f"{type(exc).__name__}: {exc}"}
    finally:
        time.sleep(0.5)
        for server in (page, sink):
            server.terminate()
            server.wait(5)
    _record(result, sink_log.read_text(errors="replace"))


def _record(result: dict[str, object], sink_hits: str) -> None:
    text = str(result.get("text") or "")
    error = result.get("error") or ""
    detail = f"{error} chromium={result.get('chromium')} t={result.get('seconds')}s"
    guarded(
        "browser: chromium starts in the taos-run@ sandbox and reads JS text",
        lambda: ("rendered-by-javascript" in text and "error" not in result, detail),
    )
    guarded(
        "browser: process group gone and temp profile deleted after the session",
        lambda: (
            result.get("group_left") == [] and result.get("profile_left") is False,
            f"pgid={result.get('pgid')} left={result.get('group_left')}"
            f" profile_left={result.get('profile_left')}",
        ),
    )
    guarded(
        "browser: no TCP listening socket in chromium (CDP over pipe only)",
        lambda: (
            result.get("tcp_listeners") == [] and bool(result.get("pgid")),
            f"listeners={result.get('tcp_listeners')}",
        ),
    )
    # Bukti bahwa permintaan memang dicoba dan ditolak proxy (bukan sekadar tidak pernah dibuat).
    refused = " ".join(str(r) for r in result.get("proxy_refused") or [])
    guarded(
        "browser: image/WebSocket to a non-allowed private endpoint never arrive",
        lambda: (
            "GET" not in sink_hits
            and "error" not in result
            and f"{OUTSIDER} is not a public address" in refused,
            f"sink log: {sink_hits.strip()[:200] or 'empty'}; proxy refused: {refused[:300]}",
        ),
    )
    guarded("browser: no chromium process left in the container", _no_chromium)
    guarded("browser: memory of one session (informational)",
            lambda: (True, f"peak PSS {result.get('peak_pss_mb')} MB, RSS sum"
                           f" {result.get('peak_rss_mb')} MB, {result.get('peak_procs')} procs,"
                           f" uid {result.get('uid')}"))  # fmt: skip


def _no_chromium() -> tuple[bool, str]:
    found = sh(["pgrep", "-a", "chromium"]).stdout.strip()
    return found == "", found or "none"
