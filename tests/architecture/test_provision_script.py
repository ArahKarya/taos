"""U3 review M6: skrip provisi (berjalan sebagai root) tidak mengikuti symlink dan menolak jalan
selagi `taos-run@<profil>` aktif. Dijalankan sungguhan dengan shim untuk perintah root
(id/getent/groupadd/useradd/usermod/systemctl/chgrp/chown/stat): chmod dan find asli."""

import getpass
import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(BASH is None, reason="bash not available")

SHIMS = {
    "id": 'case "$1" in'
    ' -u) if [ -z "$2" ]; then echo 0; elif [ "$2" = taos-dash ]; then /usr/bin/id -u;'
    ' else /usr/bin/id -u "$2"; fi;;'
    ' -g) if [ "$2" = taos-dash ]; then /usr/bin/id -g; else /usr/bin/id -g "$2"; fi;;'
    " -nG) echo users;; *) exit 0;; esac",
    "getent": '[ "$1" = group ] && echo "taos-ui:x:$(/usr/bin/id -g):"; exit 0',
    "runuser": 'shift 3; exec "$@"',  # `runuser -u <user> -- cmd`: tanpa ganti user di test
    "groupadd": 'echo "groupadd $*" >> "$SHIM_LOG"',
    "useradd": 'echo "useradd $*" >> "$SHIM_LOG"',
    "usermod": 'echo "usermod $*" >> "$SHIM_LOG"',
    "systemctl": 'echo "systemctl $*" >> "$SHIM_LOG";'
    ' if [ "$1" = list-units ]; then'
    ' if [ -n "$SHIM_UNITS" ]; then echo "$SHIM_UNITS"; elif [ -n "$SHIM_ACTIVE" ]; then'
    ' echo "taos-run@$SHIM_ACTIVE.service loaded active running"; fi; exit 0; fi;'
    ' [ "$*" = "is-active --quiet taos-run@$SHIM_ACTIVE" ]',
    "chgrp": 'echo "chgrp $*" >> "$SHIM_LOG"',
    "chown": 'echo "chown $*" >> "$SHIM_LOG"',
    "stat": 'case "$3" in *.env) echo "${SHIM_ENV_OWNER:-$SHIM_USER}";;'
    ' *) echo "$SHIM_USER";; esac',
}


def _shims(folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    for name, body in SHIMS.items():
        path = folder / name
        path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        path.chmod(0o755)
    return folder


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    profile = home / "profiles" / "demo"
    (profile / "logs").mkdir(parents=True)
    (profile / "config.yaml").write_text("x")
    (profile / "logs" / "taos.log").write_text("x")
    (profile / ".env").write_text("SECRET=1")
    for path in (profile / "config.yaml", profile / "logs" / "taos.log", profile / ".env"):
        path.chmod(0o600)
    return home


def _run(
    tmp_path: Path,
    home: Path,
    *args: str,
    active: str = "",
    extra: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    script = Path(__file__).resolve().parents[2] / "deploy" / "provision-dashboard-user.sh"
    log = tmp_path / "calls.log"
    log.write_text("")
    env = {
        "PATH": f"{_shims(tmp_path / 'bin')}:/usr/bin:/bin", "TAOS_HOME": str(home),
        "TAOS_USER": getpass.getuser(), "SHIM_USER": getpass.getuser(), "SHIM_LOG": str(log),
        "SHIM_ACTIVE": active, "PROVISION_TRUSTED_UID": str(os.getuid()),
        "PROVISION_TRUSTED_GID": str(os.getgid()), **(extra or {}),
    }  # fmt: skip
    done = subprocess.run(  # noqa: S603 - skrip repo, argumen tetap
        [str(BASH), str(script), *args], env=env, capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout + done.stderr, log.read_text()


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


def test_happy_path_shares_read_only_and_keeps_secrets_private(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, calls = _run(tmp_path, home, "demo")

    profile = home / "profiles" / "demo"
    assert code == 0, out
    assert _mode(profile / "config.yaml") == 0o640
    assert _mode(profile / "logs" / "taos.log") == 0o640
    assert _mode(profile / ".env") == 0o600
    assert "chgrp -h taos-ui" in calls
    assert all(line.startswith("chgrp -h") for line in calls.splitlines() if "chgrp" in line)


def test_symlink_anywhere_stops_before_any_change(tmp_path: Path) -> None:
    home = _home(tmp_path)
    profile = home / "profiles" / "demo"
    target = tmp_path / "etc-shadow"
    target.write_text("root-only")
    target.chmod(0o600)
    os.symlink(target, profile / "logs" / "taos.log.1")

    code, out, calls = _run(tmp_path, home, "demo")

    assert code == 1
    assert "symlink found" in out
    assert "chgrp" not in calls  # tidak ada yang diubah
    assert "useradd" not in calls
    assert _mode(target) == 0o600
    assert _mode(profile / "config.yaml") == 0o600


def test_symlinked_profile_dir_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    real = home / "profiles" / "demo"
    real.rename(tmp_path / "elsewhere")
    os.symlink(tmp_path / "elsewhere", real)

    code, out, calls = _run(tmp_path, home)

    assert code == 1
    assert "symlink" in out
    assert "chgrp" not in calls


def test_refuses_while_daemon_active_unless_forced(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, calls = _run(tmp_path, home, "demo", active="demo")
    forced, _out, forced_calls = _run(tmp_path, home, "--force", "demo", active="demo")

    assert code == 1
    assert "still active: taos-run@demo.service" in out
    assert "chgrp" not in calls
    assert forced == 0
    assert "chgrp -h" in forced_calls


def test_data_hub_tree_is_created_setgid_and_existing_files_become_group_readable(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)
    series = home / "data" / "market" / "binance" / "BTC-USDT" / "1h"
    series.mkdir(parents=True)
    (series / "2024-01.parquet").write_bytes(b"x")
    (series / "2024-01.parquet").chmod(0o600)
    (home / "data" / "market" / ".hub.lock").write_bytes(b"")
    (home / "data" / "market" / ".hub.lock").chmod(0o600)

    code, out, calls = _run(tmp_path, home, "demo")

    assert code == 0, out
    assert _mode(home / "data") == 0o2750
    assert _mode(home / "data" / "market") == 0o2750
    assert _mode(series) == 0o2750
    assert _mode(series / "2024-01.parquet") == 0o640
    assert _mode(home / "data" / "market" / ".hub.lock") == 0o600  # tersembunyi: tetap privat
    assert "chown" not in calls  # sudah ada (milik taos): diubah lewat fd, bukan chown jalur


def test_fresh_home_without_a_hub_gets_the_empty_tree(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, _calls = _run(tmp_path, home, "demo")

    assert code == 0, out
    assert (home / "data" / "market").is_dir()
    assert _mode(home / "data" / "market") == 0o2750


def test_symlink_inside_the_hub_stops_before_any_change(tmp_path: Path) -> None:
    home = _home(tmp_path)
    series = home / "data" / "market" / "binance"
    series.mkdir(parents=True)
    target = tmp_path / "secret"
    target.write_text("root-only")
    os.symlink(target, series / "evil.parquet")

    code, out, calls = _run(tmp_path, home, "demo")

    assert code == 1
    assert "symlink found" in out
    assert "chgrp" not in calls
    assert "chown" not in calls


def test_symlinked_hub_root_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", home / "data")

    code, out, calls = _run(tmp_path, home, "demo")

    assert code == 1
    assert "symlink" in out
    assert "chgrp" not in calls


def test_fresh_hub_dirs_are_made_as_taos_then_fixed_through_fds(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, calls = _run(tmp_path, home, "demo")

    assert code == 0, out
    assert "chown" not in calls  # tak ada chown jalur sebagai root
    assert _mode(home / "data") == 0o2750
    assert _mode(home / "data" / "market") == 0o2750


def test_any_active_taos_unit_blocks_provisioning_not_only_the_named_profile(
    tmp_path: Path,
) -> None:
    home = _home(tmp_path)

    other, out, calls = _run(tmp_path, home, "demo", active="binance-testnet")
    dashboard, dash_out, _ = _run(
        tmp_path, home, "demo", extra={"SHIM_UNITS": "taos-dashboard@demo.service loaded active"}
    )
    forced, _o, _c = _run(tmp_path, home, "--force", "demo", active="binance-testnet")

    assert other == 1
    assert "taos-run@binance-testnet.service" in out
    assert "chgrp" not in calls
    assert dashboard == 1
    assert "taos-dashboard@demo.service" in dash_out
    assert forced == 0


def test_env_not_owned_by_the_daemon_user_aborts_before_any_change(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, calls = _run(tmp_path, home, "demo", extra={"SHIM_ENV_OWNER": "root"})

    assert code == 1
    assert ".env is not owned by" in out
    assert "chgrp" not in calls
    assert _mode(home / "profiles" / "demo" / "config.yaml") == 0o600  # tak disentuh


def test_a_hardlinked_secret_is_refused_loudly_and_never_widened(tmp_path: Path) -> None:
    home = _home(tmp_path)
    env = home / "profiles" / "demo" / ".env"
    os.link(env, tmp_path / "alias")  # nlink 2: bisa menunjuk berkas lain

    code, out, _calls = _run(tmp_path, home, "demo")

    assert code == 1
    assert "more than one hard link" in out
    assert _mode(env) == 0o600


def test_token_is_handed_over_and_a_hardlinked_token_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    token = home / "profiles" / "demo" / "dashboard.token"
    token.write_text("t")
    token.chmod(0o644)

    code, out, _calls = _run(tmp_path, home, "demo")
    assert code == 0, out
    assert _mode(token) == 0o600

    os.link(token, tmp_path / "token-alias")
    again, out2, _c = _run(tmp_path, home, "demo")
    assert again == 1
    assert "dashboard.token" in out2
    assert "hard link" in out2


def test_an_untrusted_helper_or_script_directory_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)

    code, out, calls = _run(
        tmp_path, home, "demo", extra={"PROVISION_TRUSTED_UID": str(os.getuid() + 1)}
    )

    assert code == 1
    assert "untrusted" in out
    assert "chgrp" not in calls


def test_secrets_and_token_pass_runs_after_every_tree_pass(repo_root: Path) -> None:
    script = (repo_root / "deploy" / "provision-dashboard-user.sh").read_text(encoding="utf-8")
    trees = script.index("Lintasan 1")
    secrets_pass = script.index("Lintasan 2")
    assert trees < secrets_pass
    assert script.index("handover", secrets_pass) > secrets_pass
    assert '--gid "$TAOS_GID" --mode 0600 file' in script  # grup juga dikembalikan ke taos


def test_no_plain_chmod_chgrp_or_chown_touches_the_taos_owned_tree(repo_root: Path) -> None:
    """Root tidak boleh `chmod`/`chgrp`/`chown` jalur milik taos (symlink/TOCTOU); hanya lewat
    deploy/share_tree.py (fd O_NOFOLLOW) atau `runuser -u taos`. Pengecualian: TAOS_HOME sendiri."""
    script = (repo_root / "deploy" / "provision-dashboard-user.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    plain = [
        line.strip()
        for line in code.splitlines()
        if re.search(r"\b(chmod|chgrp|chown)\b", line) and "runuser" not in line
    ]
    assert plain == ['chgrp -h "$UI_GROUP" "$TAOS_HOME"', 'chmod 0750 "$TAOS_HOME"']
    assert '"$PY" -I "$SHARE"' in code


def test_hub_dirs_are_created_by_taos_not_by_root(repo_root: Path) -> None:
    """M1: root tidak membuat folder di dalam pohon milik taos (TOCTOU `[ -e ] || install`)."""
    script = (repo_root / "deploy" / "provision-dashboard-user.sh").read_text(encoding="utf-8")
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    assert 'runuser -u "$TAOS_USER" -- mkdir -p "$HUB/market"' in code
    assert "install -d" not in code


def _copied_scripts(tmp_path: Path, mode: int) -> Path:
    """Salinan skrip + pembantu dengan izin seperti `git archive` (folder/berkas 775)."""
    src = Path(__file__).resolve().parents[2] / "deploy"
    dest = tmp_path / "deploy-copy"
    dest.mkdir()
    for name in ("provision-dashboard-user.sh", "share_tree.py"):
        (dest / name).write_bytes((src / name).read_bytes())
        (dest / name).chmod(mode)
    dest.chmod(mode)
    return dest


def _run_copy(tmp_path: Path, home: Path, deploy: Path, gid: int) -> tuple[int, str]:
    env = {
        "PATH": f"{_shims(tmp_path / 'bin')}:/usr/bin:/bin", "TAOS_HOME": str(home),
        "TAOS_USER": getpass.getuser(), "SHIM_USER": getpass.getuser(),
        "SHIM_LOG": str(tmp_path / "calls.log"), "SHIM_ACTIVE": "",
        "PROVISION_TRUSTED_UID": str(os.getuid()), "PROVISION_TRUSTED_GID": str(gid),
    }  # fmt: skip
    done = subprocess.run(  # noqa: S603 - salinan skrip repo, argumen tetap
        [str(BASH), str(deploy / "provision-dashboard-user.sh"), "demo"],
        env=env, capture_output=True, text=True, check=False,
    )  # fmt: skip
    return done.returncode, done.stdout + done.stderr


def test_group_writable_only_by_the_trusted_group_is_accepted(tmp_path: Path) -> None:
    """`git archive` + tar sebagai root menghasilkan 775 grup root: hanya root yang menulis."""
    home = _home(tmp_path)
    deploy = _copied_scripts(tmp_path, 0o775)

    code, out = _run_copy(tmp_path, home, deploy, os.getgid())

    assert "untrusted" not in out, out
    assert code == 0, out


def test_group_writable_by_another_group_or_world_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    for sub, mode, gid in (("g", 0o775, os.getgid() + 1), ("w", 0o777, os.getgid())):
        (tmp_path / sub).mkdir()
        deploy = _copied_scripts(tmp_path / sub, mode)

        code, out = _run_copy(tmp_path, home, deploy, gid)

        assert code == 1, (sub, out)
        assert "untrusted" in out
