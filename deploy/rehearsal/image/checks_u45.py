"""Cek U4a/U4b/U5 lewat HTTPS tailnet, di profil pertama (paper: tanpa tunda pelonggaran).

Urutan sengaja: setelan (pengetatan) -> kunci (set/unset) -> strategi (simpan staged + aktifkan)
-> checklist promosi (baca) -> `daemon-restart` dari web (exit 75, systemd menyalakan lagi) ->
guard anti-brick: config buruk yang ditulis penulis setelan web dipulihkan `taos config-recover`
(ExecStartPre pertama) saat systemd me-restart, daemon tetap jalan.
"""

import hashlib
import json

from rh_common import (
    HOME,
    OPERATOR,
    PROFILES,
    PY,
    STRATEGY,
    action,
    brief,
    data,
    error_code,
    guarded,
    http,
    sh,
    unix_listening,
    wait_for,
)

API = "/api/v1/profiles"
PROFILE = PROFILES[0]
ROOT = HOME / "profiles" / PROFILE
BACKUPS = ROOT / ".settings-backup"


def _refusal(reply: dict[str, object]) -> str | None:
    """`result_code` dari penolakan daemon (`error.code` = `refused`)."""
    body = reply.get("json")
    err = body.get("error") if isinstance(body, dict) else None
    return str(err.get("result_code")) if isinstance(err, dict) else None


def _show(prop: str) -> str:
    unit = f"taos-run@{PROFILE}"
    return sh(["systemctl", "show", "-p", prop, "--value", unit]).stdout.strip()


def _settings() -> dict[str, object]:
    return data(http(OPERATOR, "GET", f"{API}/{PROFILE}/settings"))


def _field(found: dict[str, object], path: str) -> object:
    for section in found.get("sections") or []:  # type: ignore[union-attr]
        for item in section.get("fields") or []:
            if item.get("path") == path:
                return item.get("value")
    return None


def _apply_tightening() -> tuple[bool, str]:
    before = _settings()
    base = (before.get("file") or {}).get("file_hash")  # type: ignore[union-attr]
    old = str(_field(before, "risk.max_order_pct"))
    new = "1.5" if old != "1.5" else "1.25"
    body = {"base_hash": base, "confirm": PROFILE,
            "changes": [{"path": "risk.max_order_pct", "value": new}]}  # fmt: skip
    reply = action(OPERATOR, PROFILE, "settings-apply", body)
    stale = action(OPERATOR, PROFILE, "settings-apply", body)  # base_hash lama = 409
    found = data(reply)
    result = found.get("result") or {}
    after = _settings()
    mode = oct((ROOT / "config.yaml").stat().st_mode & 0o777)
    marker = (BACKUPS / "pending.json").exists()
    ok = found.get("result_code") == "applied" and _field(after, "risk.max_order_pct") == new
    ok = ok and _refusal(stale) == "stale_base" and mode == "0o640" and marker
    ok = ok and (after.get("running") or {}).get("restart_required") is True  # type: ignore[union-attr]
    return ok, (
        f"max_order_pct {old} -> {new}: {found.get('result_code')}, backup"
        f" {result.get('backup')}; replay with old base -> {_refusal(stale)}; config.yaml"
        f" {mode}; pending.json={marker}"  # type: ignore[union-attr]
    )


def _secrets() -> tuple[bool, str]:
    value = "ghp_" + "R" * 36
    env = ROOT / ".env"
    set_ = action(OPERATOR, PROFILE, "secret-set",
                  {"confirm": PROFILE, "name": "GITHUB_TOKEN", "value": value})  # fmt: skip
    listed = data(http(OPERATOR, "GET", f"{API}/{PROFILE}/secrets"))
    has_value = value in env.read_text(encoding="utf-8")
    leaked = value in json.dumps(set_) or value in json.dumps(listed)
    unset = action(OPERATOR, PROFILE, "secret-unset", {"confirm": PROFILE, "name": "GITHUB_TOKEN"})
    bad = action(OPERATOR, PROFILE, "secret-set",
                 {"confirm": PROFILE, "name": "GITHUB_TOKEN", "value": "x y"})  # fmt: skip
    mode = oct(env.stat().st_mode & 0o777)
    journal = sh(["journalctl", "-b", "-u", f"taos-run@{PROFILE}", "-o", "cat", "--no-pager"])
    in_log = value in journal.stdout or value in _logs()
    ok = data(set_).get("result_code") == "secret_set" and has_value and not leaked
    ok = ok and data(unset).get("result_code") == "secret_unset" and mode == "0o600"
    ok = ok and error_code(bad) == "bad_secret_format" and not in_log
    ok = ok and value not in env.read_text(encoding="utf-8")
    return ok, (
        f"set {data(set_).get('result_code')} (in .env={has_value}, echoed={leaked});"
        f" unset {data(unset).get('result_code')}; bad shape -> {error_code(bad)};"
        f" .env {mode}; value in journal/logs={in_log}"
    )


def _logs() -> str:
    return "".join(p.read_text(errors="replace") for p in (ROOT / "logs").glob("*.log*"))


def _strategy_edit() -> tuple[bool, str]:
    name = STRATEGY[PROFILE]
    skill = ROOT / "skills" / name / "SKILL.md"
    source = data(http(OPERATOR, "GET", f"{API}/{PROFILE}/strategies/{name}/source"))
    content = str(source.get("content"))
    edited = content.rstrip("\n") + "\n\n<!-- rehearsal edit -->\n"
    before = skill.read_bytes()
    save = action(
        OPERATOR,
        PROFILE,
        "strategy-save",
        {"strategy": name, "content": edited, "base_sha256": source.get("sha256")},
    )
    staged = data(save).get("result") or {}
    untouched = skill.read_bytes() == before  # aktif: simpan = versi staged, berkas tetap
    sha = staged.get("sha256") or hashlib.sha256(edited.encode()).hexdigest()  # type: ignore[union-attr]
    activate = action(
        OPERATOR,
        PROFILE,
        "strategy-activate",
        {
            "strategy": name,
            "sha256": sha,
            "confirm": PROFILE,
            "version_id": staged.get("version_id"),
        },
    )  # type: ignore[union-attr]
    written = "<!-- rehearsal edit -->" in skill.read_text(encoding="utf-8")
    mode = oct(skill.stat().st_mode & 0o777)
    ok = data(save).get("result_code") == "staged" and untouched
    ok = ok and data(activate).get("result_code") == "activated" and written and mode == "0o640"
    return ok, (
        f"save -> {data(save).get('result_code')} (file untouched={untouched});"
        f" activate -> {data(activate).get('result_code') or brief(activate)[:120]}"
        f" (file has edit={written}, {mode})"
    )


def _promotion() -> tuple[bool, str]:
    found = data(http(OPERATOR, "GET", f"{API}/{PROFILE}/promotion"))
    nxt = found.get("next") or {}
    ok = found.get("evaluated") is True and found.get("current_mode") == "paper"
    ok = ok and nxt.get("mode") == "shadow" and nxt.get("applies_here") is False  # type: ignore[union-attr]
    return ok, json.dumps({
        "evaluated": found.get("evaluated"), "current": found.get("current_mode"),
        "running": found.get("running_mode"), "next": nxt.get("mode"),  # type: ignore[union-attr]
        "applies_here": nxt.get("applies_here"),  # type: ignore[union-attr]
    })[:300]  # fmt: skip


def _back_up(before_pid: str) -> bool:
    def ready() -> bool:
        return (
            _show("ActiveState") == "active"
            and _show("MainPID") not in {before_pid, "0"}
            and unix_listening(ROOT / "rpc-ui.sock")
        )

    return wait_for(ready, 120)


def _web_restart() -> tuple[bool, str]:
    pid = _show("MainPID")
    reply = action(OPERATOR, PROFILE, "daemon-restart", {"confirm": PROFILE})
    up = _back_up(pid)
    after = _settings()
    running = after.get("running") or {}
    marker = (BACKUPS / "pending.json").exists()  # dikonfirmasi = dihapus `taos run`
    ok = data(reply).get("result_code") == "restarting" and up and not marker
    ok = ok and running.get("restart_required") is False  # type: ignore[union-attr]
    return ok, (
        f"{data(reply).get('result_code') or brief(reply)[:120]}; pid {pid} -> {_show('MainPID')}"
        f" (exit 75 -> systemd); running {json.dumps(running)[:160]}; pending.json={marker}"
    )


def _rollbacks() -> int:
    audit = http(OPERATOR, "GET", f"{API}/{PROFILE}/audit?kind=settings_change&limit=100")
    items = (audit.get("json") or {}).get("data", [])  # type: ignore[union-attr]
    return sum(1 for i in items if i.get("summary_code") == "config_rolled_back")


def _transient_failure() -> tuple[bool, str]:
    """Review M3: pengetatan web yang VALID tidak dibatalkan oleh start yang gagal sementara.

    Folder log dibuat tidak bisa ditulis user `taos` (kegagalan doctor `logs`, bukan isi berkas):
    ExecStartPre gagal, systemd mencoba lagi (config-recover berjalan di setiap percobaan). Kode
    lama memulihkan backup pada percobaan kedua ("start sebelumnya tidak selesai")."""
    found = _settings()
    old = str(_field(found, "risk.max_order_pct"))
    new = "1.1" if old != "1.1" else "1.05"
    body = {"base_hash": (found.get("file") or {}).get("file_hash"), "confirm": PROFILE,  # type: ignore[union-attr]
            "changes": [{"path": "risk.max_order_pct", "value": new}]}  # fmt: skip
    applied = data(action(OPERATOR, PROFILE, "settings-apply", body)).get("result_code")
    before = _rollbacks()
    logs = ROOT / "logs"
    mode = logs.stat().st_mode & 0o7777  # setgid (2750, grup taos-ui) ikut dipulihkan
    restarts = int(_show("NRestarts") or 0)
    pid = _show("MainPID")
    try:
        logs.chmod(0o000)
        sh(["systemctl", "restart", f"taos-run@{PROFILE}"], timeout=180)
        retried = wait_for(lambda: int(_show("NRestarts") or 0) >= restarts + 2, 120)
    finally:
        logs.chmod(mode)
    up = _back_up(pid)
    kept = f"max_order_pct: {new}" in (ROOT / "config.yaml").read_text(encoding="utf-8")
    after = _rollbacks()
    ok = applied == "applied" and retried and up and kept and after == before
    return ok, (
        f"tightening {old} -> {new}: {applied}; logs unwritable -> start retried"
        f" {int(_show('NRestarts') or 0) - restarts}x (>=2: {retried}); back up={up};"
        f" tightening kept={kept}; config_rolled_back {before} -> {after}"
    )


BRICK = """
import sys
from datetime import UTC, datetime
from taos.config.profile import profile_paths
from taos.settings.configwrite import write_config
from taos.settings.files import read_bytes
paths = profile_paths(sys.argv[1])
old = read_bytes(paths.config)
bad = old.replace(b"mode: paper", b"mode: nonsense", 1)
write_config(paths, old, lambda _n: bad, now=datetime.now(UTC), web=True)
"""


def _brick_guard() -> tuple[bool, str]:
    good = (ROOT / "config.yaml").read_bytes()
    # Penulis setelan web yang SAMA (dengan penanda guard), dengan isi yang sengaja rusak:
    # meniru tulisan web yang lolos validasi tetapi tidak bisa start.
    wrote = sh([PY, "-c", BRICK, PROFILE], user="taos", env={"TAOS_HOME": str(HOME)})
    refused = action(OPERATOR, PROFILE, "daemon-restart", {"confirm": PROFILE})
    pid = _show("MainPID")
    sh(["systemctl", "restart", f"taos-run@{PROFILE}"], timeout=180)
    up = _back_up(pid)
    restored = (ROOT / "config.yaml").read_bytes() == good
    found = _settings()
    recovery = found.get("recovery") or {}
    audit = http(OPERATOR, "GET", f"{API}/{PROFILE}/audit?kind=settings_change&limit=50")
    items = (audit.get("json") or {}).get("data", [])  # type: ignore[union-attr]
    rolled = any(i.get("summary_code") == "config_rolled_back" for i in items)
    ok = wrote.returncode == 0 and _refusal(refused) == "config_invalid" and up and restored
    ok = ok and bool(recovery) and rolled
    return ok, (
        f"bad write rc={wrote.returncode}; web daemon-restart -> {brief(refused)[:110]};"
        f" systemctl restart: up={up}, config restored={restored},"
        f" recovery={json.dumps(recovery)[:120]}, audit config_rolled_back={rolled}"
    )


def run() -> None:
    guarded(f"u4a: settings-apply tightening + stale_base ({PROFILE})", _apply_tightening)
    guarded(f"u4a: secret-set/unset, never echoed or logged ({PROFILE})", _secrets)
    guarded(f"u4b: strategy-save staged + strategy-activate ({PROFILE})", _strategy_edit)
    guarded(f"u5: promotion checklist read ({PROFILE})", _promotion)
    guarded(f"u4a: daemon-restart from the web (exit 75 -> systemd) ({PROFILE})", _web_restart)
    guarded(f"m3: a transient start failure keeps a valid web tightening ({PROFILE})",
            _transient_failure)  # fmt: skip
    guarded(f"u4a: brick guard rolls back a bad web config at start ({PROFILE})", _brick_guard)
