"""deploy/share_tree.py (dijalankan root): aman symlink/hardlink, hanya milik uid, berbasis fd."""

import importlib.util
import os
import stat
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("share_tree", REPO / "deploy" / "share_tree.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


share = _load()
UID, GID = os.getuid(), os.getgid()


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.lstat().st_mode)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home"
    (root / "data" / "a" / "b").mkdir(parents=True)
    (root / "data" / "a" / "b" / "f.parquet").write_bytes(b"x")
    (root / "data" / "a" / "g.parquet").write_bytes(b"x")
    for folder in (root / "data", root / "data" / "a", root / "data" / "a" / "b"):
        folder.chmod(0o700)
    for file in (root / "data" / "a" / "b" / "f.parquet", root / "data" / "a" / "g.parquet"):
        file.chmod(0o600)
    return root


def _tree(home: Path, **kw: int) -> int:
    return share.share_tree(str(home), str(home / "data"), uid=kw.get("uid", UID), gid=GID)


def _one(home: Path, rel: str, **kw: object) -> int:
    args = {"uid": UID, "gid": None, "mode": 0o640, "want_dir": False, "lenient": False, **kw}
    return share.share_one(str(home), str(home / rel), **args)


def test_tree_gets_group_readable_modes(home: Path) -> None:
    assert _tree(home) == 0
    data = home / "data"
    assert _mode(data / "a" / "g.parquet") == 0o640
    assert _mode(data / "a" / "b" / "f.parquet") == 0o640
    for folder in (data, data / "a", data / "a" / "b"):
        assert _mode(folder) == 0o2750


def test_symlinks_are_never_followed_or_changed_and_are_reported(
    home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret = tmp_path / "root-secret"
    secret.write_bytes(b"s")
    secret.chmod(0o600)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o700)
    (outside / "inner").write_bytes(b"x")
    (outside / "inner").chmod(0o600)
    (home / "data" / "a" / "link-file").symlink_to(secret)
    (home / "data" / "a" / "link-dir").symlink_to(outside)

    refused = _tree(home)

    assert refused >= 1  # symlink berkas dilaporkan
    assert _mode(secret) == 0o600
    assert _mode(outside) == 0o700
    assert _mode(outside / "inner") == 0o600
    assert "refused" in capsys.readouterr().err


def test_a_symlinked_top_or_intermediate_component_is_refused(home: Path, tmp_path: Path) -> None:
    (home / "alias").symlink_to(home / "data")
    assert share.share_tree(str(home), str(home / "alias"), uid=UID, gid=GID) == 1
    assert _mode(home / "data") == 0o700
    assert _one(home, "alias/a/g.parquet") == 1  # komponen tengah symlink
    assert _mode(home / "data" / "a" / "g.parquet") == 0o600


def test_paths_outside_the_trusted_root_are_refused(home: Path, tmp_path: Path) -> None:
    other = tmp_path / "elsewhere"
    other.write_bytes(b"x")
    other.chmod(0o600)
    assert (
        share.share_one(str(home), str(other), uid=UID, gid=None, mode=0o640, want_dir=False) == 1
    )
    assert _mode(other) == 0o600


def test_entries_owned_by_someone_else_are_refused_and_counted(home: Path) -> None:
    refused = _tree(home, uid=UID + 1)
    assert refused == 5  # 3 folder + 2 berkas
    assert _mode(home / "data" / "a" / "g.parquet") == 0o600
    assert _mode(home / "data") == 0o700


def test_hardlinked_files_are_skipped_in_trees_and_refused_as_targets(
    home: Path, tmp_path: Path
) -> None:
    target = home / "data" / "a" / "g.parquet"
    os.link(target, tmp_path / "alias")  # nlink 2: mungkin menunjuk berkas root
    assert _tree(home) == 1
    assert _mode(target) == 0o600
    assert _one(home, "data/a/g.parquet", mode=0o640) == 1


def test_missing_targets_are_silent_and_ok(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _one(home, "data/a/absent") == 0
    assert _one(home, "data/absent/deeper.parquet") == 0
    assert share.share_tree(str(home), str(home / "nope"), uid=UID, gid=GID) == 0
    assert capsys.readouterr().err == ""


def test_existing_but_refused_target_fails_unless_lenient(home: Path) -> None:
    file = home / "data" / "a" / "g.parquet"
    assert _one(home, "data/a/g.parquet", uid=UID + 1) == 1
    assert _one(home, "data/a/g.parquet", uid=UID + 1, lenient=True) == 0
    assert _mode(file) == 0o600


def test_hidden_entries_are_left_private_and_not_walked(home: Path) -> None:
    data = home / "data"
    (data / ".hub.lock").write_bytes(b"")
    (data / ".hub.lock").chmod(0o600)
    (data / ".backup").mkdir()
    (data / ".backup" / "f").write_bytes(b"x")
    (data / ".backup" / "f").chmod(0o600)

    assert _tree(home) == 0

    assert _mode(data / ".hub.lock") == 0o600
    assert _mode(data / ".backup" / "f") == 0o600


def test_single_modes_group_reset_and_kind_checks(home: Path) -> None:
    file = home / "data" / "a" / "g.parquet"
    assert _one(home, "data/a/g.parquet", mode=0o600, gid=GID) == 0
    assert _mode(file) == 0o600
    assert _one(home, "data/a/g.parquet", want_dir=True) == 1  # berkas, bukan folder
    assert _one(home, "data", want_dir=True, mode=0o750) == 0
    assert _mode(home / "data") == 0o750
    assert _one(home, "data", want_dir=False) == 1  # folder, bukan berkas


class _Spy:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[tuple[int, int]] = []
        monkeypatch.setattr(share.os, "fchown", lambda _fd, uid, gid: self.calls.append((uid, gid)))


def _hand(
    home: Path, rel: str = "token", *, uid: int = UID, to_uid: int = UID + 5, to_gid: int = GID + 5
) -> int:
    path = str(home / rel)
    return share.handover(str(home), path, uid=uid, to_uid=to_uid, to_gid=to_gid, mode=0o600)


def test_handover_chowns_a_taos_file_to_the_dashboard_user_via_fd(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy = _Spy(monkeypatch)
    token = home / "token"
    token.write_text("t")
    token.chmod(0o644)
    assert _hand(home) == 0
    assert spy.calls == [(UID + 5, GID + 5)]
    assert _mode(token) == 0o600


def test_handover_is_idempotent_when_the_dashboard_user_already_owns_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spy = _Spy(monkeypatch)
    token = home / "token"
    token.write_text("t")
    token.chmod(0o644)
    assert _hand(home, to_uid=UID) == 0  # pemilik sudah to_uid
    assert spy.calls == []
    assert _mode(token) == 0o600


@pytest.mark.parametrize("case", ["hardlink", "symlink", "directory", "foreign_owner"])
def test_handover_refuses_everything_else(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    spy = _Spy(monkeypatch)
    token = home / "token"
    other = tmp_path / "other"
    other.write_text("x")
    other.chmod(0o600)
    owner = UID
    if case == "hardlink":
        token.write_text("t")
        os.link(token, tmp_path / "alias")
    elif case == "symlink":
        token.symlink_to(other)
    elif case == "directory":
        token.mkdir()
    else:
        token.write_text("t")
        owner = UID + 1  # pemilik sebenarnya bukan taos maupun dashboard
    assert _hand(home, uid=owner) == 1
    assert spy.calls == []
    assert _mode(other) == 0o600


def test_handover_of_a_missing_token_is_silent(home: Path) -> None:
    assert _hand(home, "absent-token") == 0


def test_cli_exit_codes(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base = ["--root", str(home), "--uid", str(UID)]
    assert share.main([*base, "--gid", str(GID), "tree", str(home / "data")]) == 0
    assert _mode(home / "data" / "a" / "g.parquet") == 0o640
    assert (
        share.main([*base, "--mode", "0600", "file", str(home / "data" / "a" / "g.parquet")]) == 0
    )
    bad = [
        "--root",
        str(home),
        "--uid",
        str(UID + 1),
        "file",
        str(home / "data" / "a" / "g.parquet"),
    ]
    assert share.main(bad) == 1
    assert "REFUSED" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        share.main([*base, "tree", str(home / "data")])  # tree butuh --gid
    with pytest.raises(SystemExit):
        share.main([*base, "handover", str(home / "x")])  # handover butuh --to-uid/--to-gid
