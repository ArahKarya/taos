"""U4b (B62): baca/tulis SKILL.md daemon: tanpa symlink, atomik, compare-and-swap, izin folder."""

import hashlib
import os
import stat
from pathlib import Path
from unittest import mock

import pytest

from taos.skills import strategy_file
from taos.skills.strategy_file import FileRefused, make_folder, read_live, write_atomic


def _skills(tmp_path: Path) -> Path:
    skills = tmp_path / "skills"
    (skills / "demo").mkdir(parents=True)
    (skills / "demo" / "SKILL.md").write_text("one\n", encoding="utf-8")
    return skills


def _code(call: object) -> str:
    with pytest.raises(FileRefused) as caught:
        call()  # type: ignore[operator]
    return caught.value.code


def test_write_is_compare_and_swap(tmp_path: Path) -> None:
    skills = _skills(tmp_path)
    live = read_live(skills, "demo")

    assert _code(lambda: write_atomic(live.folder, b"two\n", "0" * 64)) == "base_changed"
    write_atomic(live.folder, b"two\n", live.sha256)
    assert (skills / "demo" / "SKILL.md").read_text() == "two\n"
    assert [p.name for p in live.folder.iterdir()] == ["SKILL.md"]  # tmp tidak tertinggal


def test_a_change_between_check_and_replace_aborts(tmp_path: Path) -> None:
    """Penulis lain (kurator, agent) mengganti berkas tepat saat simpan: dibatalkan."""
    skills = _skills(tmp_path)
    live = read_live(skills, "demo")
    real = strategy_file.current_sha

    def racing(folder: Path) -> str | None:
        (folder / "SKILL.md").write_text("curator\n", encoding="utf-8")
        return real(folder)

    with mock.patch.object(strategy_file, "current_sha", racing):
        assert _code(lambda: write_atomic(live.folder, b"two\n", live.sha256)) == "base_changed"
    assert (skills / "demo" / "SKILL.md").read_text() == "curator\n"


def test_symlinks_are_refused_at_every_level(tmp_path: Path) -> None:
    skills = _skills(tmp_path)
    (skills / "file-link").mkdir()
    (skills / "file-link" / "SKILL.md").symlink_to(skills / "demo" / "SKILL.md")
    (skills / "dir-link").symlink_to(skills / "demo")
    linked_root = tmp_path / "root-link"
    linked_root.symlink_to(skills)

    assert _code(lambda: read_live(skills, "file-link")) == "symlink_refused"
    assert _code(lambda: read_live(skills, "dir-link")) == "symlink_refused"
    assert _code(lambda: read_live(linked_root, "demo")) == "symlink_refused"
    assert _code(lambda: read_live(skills, "../demo")) == "unknown_strategy"


def test_oversize_and_non_regular_files_are_refused(tmp_path: Path) -> None:
    skills = _skills(tmp_path)
    (skills / "big").mkdir()
    (skills / "big" / "SKILL.md").write_bytes(b"x" * (strategy_file.MAX_FILE_BYTES + 1))
    (skills / "fifo").mkdir()
    os.mkfifo(skills / "fifo" / "SKILL.md")

    assert _code(lambda: read_live(skills, "big")) == "too_large"
    assert _code(lambda: read_live(skills, "fifo")) == "not_regular_file"


def test_shared_folder_keeps_0640_and_private_keeps_0600(tmp_path: Path) -> None:
    skills = _skills(tmp_path)
    private = read_live(skills, "demo")
    write_atomic(private.folder, b"two\n", private.sha256)
    shared = skills / "demo"
    shared.chmod(0o2750)
    write_atomic(shared, b"three\n", hashlib.sha256(b"two\n").hexdigest())
    shared.chmod(0o700)

    mode = stat.S_IMODE((shared / "SKILL.md").stat().st_mode)
    assert mode == 0o640


def test_make_folder_refuses_existing_names(tmp_path: Path) -> None:
    skills = _skills(tmp_path)

    assert _code(lambda: make_folder(skills, "demo")) == "exists"
    assert make_folder(skills, "fresh").is_dir()
