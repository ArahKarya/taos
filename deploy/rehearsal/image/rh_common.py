"""Bantuan bersama untuk cek gladi bersih (root, di dalam container)."""

import json
import os
import secrets
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
RESULTS = Path("/var/log/taos-rehearsal/results.jsonl")
HOME = Path("/var/lib/taos")
PROFILES = ("binance-testnet", "hl-perps-paper")
STRATEGY = {"binance-testnet": "ema-trend-4h", "hl-perps-paper": "ema-trend-perps-4h"}
PI_IP = "100.100.1.1"
OPERATOR, VIEWER, TAGGED, OUTSIDER = "100.101.1.2", "100.101.1.3", "100.101.1.4", "192.168.77.2"
ORIGIN = "https://pi.tail-rehearsal.ts.net:8443"
TAOS = "/opt/taos/.venv/bin/taos"
PY = "/opt/taos/.venv/bin/python"


def record(name: str, ok: bool, detail: str) -> bool:
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    with RESULTS.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps({"name": name, "ok": ok, "detail": detail}) + "\n")
    print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
    return ok


def guarded(name: str, check: Callable[[], tuple[bool, str]]) -> bool:
    """Satu cek; exception = FAIL berisi pesannya (gladi tidak boleh berhenti di tengah)."""
    try:
        ok, detail = check()
    except Exception as exc:
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    return record(name, ok, detail)


def sh(
    cmd: list[str],
    *,
    user: str | None = None,
    timeout: float = 120,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    prefix = ["sudo", "-u", user] if user else []
    if user and env:
        prefix += [f"{k}={v}" for k, v in env.items()]
    return subprocess.run(  # noqa: S603 - perintah tetap milik gladi
        [*prefix, *cmd],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        env=None if user else {**os.environ, **(env or {})},
    )


def taos_cli(
    *args: str, user: str = "taos", timeout: float = 180
) -> subprocess.CompletedProcess[str]:
    return sh([TAOS, *args], user=user, env={"TAOS_HOME": str(HOME)}, timeout=timeout)


def http(  # noqa: PLR0913
    src: str,
    method: str,
    path: str,
    body: object = None,
    headers: dict[str, str] | None = None,
    *,
    netns: bool = True,
    timeout: float = 15,
) -> dict[str, object]:
    spec = json.dumps(
        {
            "src": src,
            "method": method,
            "path": path,
            "body": body,
            "headers": headers or {},
            "timeout": timeout,
        }
    )
    cmd = ["/usr/bin/python3", str(HERE / "httpc.py"), spec]
    if netns:
        cmd = ["ip", "netns", "exec", "tailnet-client", *cmd]
    done = sh(cmd, timeout=timeout + 15)
    if done.returncode != 0:
        return {"status": None, "json": None, "error": done.stderr.strip()[-300:]}
    return json.loads(done.stdout)


def action(  # noqa: PLR0913
    src: str,
    profile: str,
    name: str,
    body: dict[str, object] | None = None,
    *,
    origin: str | None = ORIGIN,
    header: bool = True,
    key: str | None = None,
) -> dict[str, object]:
    payload = {"idempotency_key": key or new_key(), **(body or {})}
    headers = {"Origin": origin} if origin else {}
    if header:
        headers["X-TAOS-Action"] = "1"
    return http(src, "POST", f"/api/v1/profiles/{profile}/actions/{name}", payload, headers)


def new_key() -> str:
    return "rh-" + secrets.token_hex(12)


def data(reply: dict[str, object]) -> dict[str, object]:
    body = reply.get("json")
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]  # type: ignore[return-value]
    return {}


def error_code(reply: dict[str, object]) -> str | None:
    body = reply.get("json")
    if isinstance(body, dict) and isinstance(body.get("error"), dict):
        return str(body["error"].get("code"))  # type: ignore[union-attr]
    return None


def brief(reply: dict[str, object]) -> str:
    if reply.get("error"):
        return f"no HTTP answer ({reply['error']})"
    body = reply.get("json")
    text = json.dumps(body)[:240] if body is not None else str(reply.get("text", ""))[:120]
    return f"HTTP {reply.get('status')} {text}"


def rpc(path: Path, method: str, user: str) -> tuple[str, str]:
    """(`ok`|`denied`|`error`, keterangan): sambung + kirim satu baris sebagai `user`."""
    code = (
        "import json,socket,sys\n"
        "s=socket.socket(socket.AF_UNIX)\ns.settimeout(5)\n"
        "try:\n s.connect(sys.argv[1])\n"
        "except PermissionError as e:\n print('denied', e); sys.exit(0)\n"
        "s.sendall((json.dumps({'method': sys.argv[2]})+'\\n').encode())\n"
        "print('ok', s.makefile().readline().strip()[:200])\n"
    )
    done = sh(["/usr/bin/python3", "-c", code, str(path), method], user=user, timeout=20)
    out = (done.stdout or done.stderr).strip()
    word, _, rest = out.partition(" ")
    return (word if word in {"ok", "denied"} else "error"), rest or out[-200:]


def wait_for(predicate: Callable[[], bool], timeout: float, step: float = 1.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return predicate()


def unix_listening(path: Path) -> bool:
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(2)
        try:
            sock.connect(str(path))
        except OSError:
            return False
    return True
