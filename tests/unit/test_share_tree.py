"""deploy/share_tree.py (dijalankan root): aman symlink, hanya milik uid, tanpa yang tersembunyi."""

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
def tree(tmp_path: Path) -> Path:
    top = tmp_path / "data"
    (top / "a" / "b").mkdir(parents=True)
    (top / "a" / "b" / "f.parquet").write_bytes(b"x")
    (top / "a" / "g.parquet").write_bytes(b"x")
    for path in (top, top / "a", top / "a" / "b"):
        path.chmod(0o700)
    for path in (top / "a" / "b" / "f.parquet", top / "a" / "g.parquet"):
        path.chmod(0o600)
    return top


def test_tree_gets_group_readable_modes(tree: Path) -> None:
    share.share_tree(str(tree), uid=UID, gid=GID)
    assert _mode(tree / "a" / "g.parquet") == 0o640
    assert _mode(tree / "a" / "b" / "f.parquet") == 0o640
    for folder in (tree, tree / "a", tree / "a" / "b"):
        assert _mode(folder) == 0o2750


def test_symlinks_are_never_followed_or_changed(tree: Path, tmp_path: Path) -> None:
    secret = tmp_path / "root-secret"
    secret.write_bytes(b"s")
    secret.chmod(0o600)
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o700)
    (outside / "inner").write_bytes(b"x")
    (outside / "inner").chmod(0o600)
    (tree / "a" / "link-file").symlink_to(secret)
    (tree / "a" / "link-dir").symlink_to(outside)

    share.share_tree(str(tree), uid=UID, gid=GID)

    assert _mode(secret) == 0o600
    assert _mode(outside) == 0o700
    assert _mode(outside / "inner") == 0o600


def test_a_symlinked_top_is_refused(tree: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(tree)
    assert share.share_tree(str(link), uid=UID, gid=GID) == 0
    assert _mode(tree) == 0o700
    assert share.share_one(str(link), uid=UID, gid=GID, mode=0o2750, want_dir=True) is False


def test_entries_owned_by_someone_else_are_skipped(tree: Path) -> None:
    share.share_tree(str(tree), uid=UID + 1, gid=GID)  # seolah milik uid lain
    assert _mode(tree / "a" / "g.parquet") == 0o600
    assert _mode(tree) == 0o700


def test_hidden_entries_are_left_private_and_not_walked(tree: Path) -> None:
    (tree / ".hub.lock").write_bytes(b"")
    (tree / ".hub.lock").chmod(0o600)
    (tree / ".backup").mkdir()
    (tree / ".backup" / "f").write_bytes(b"x")
    (tree / ".backup" / "f").chmod(0o600)

    share.share_tree(str(tree), uid=UID, gid=GID)

    assert _mode(tree / ".hub.lock") == 0o600
    assert _mode(tree / ".backup" / "f") == 0o600


def test_single_dir_and_file_modes_and_kind_checks(tree: Path) -> None:
    file = tree / "a" / "g.parquet"
    assert share.share_one(str(file), uid=UID, gid=None, mode=0o600, want_dir=False) is True
    assert _mode(file) == 0o600
    assert share.share_one(str(file), uid=UID, gid=None, mode=0o750, want_dir=True) is False
    assert share.share_one(str(tree), uid=UID, gid=GID, mode=0o750, want_dir=True) is True
    assert _mode(tree) == 0o750


def test_cli_entry_point_applies_the_requested_action(tree: Path) -> None:
    assert share.main(["--uid", str(UID), "--gid", str(GID), "tree", str(tree)]) == 0
    assert _mode(tree / "a" / "g.parquet") == 0o640
    with pytest.raises(SystemExit):
        share.main(["--uid", str(UID), "tree", str(tree)])  # tree butuh --gid
