#!/usr/bin/env python3
"""Pengubah izin yang aman symlink untuk `provision-dashboard-user.sh` (berjalan sebagai ROOT).

Pohon yang dibagikan dimiliki user daemon (`taos`), yang bisa menukar entri dengan symlink kapan
saja. `chmod`/`chgrp`/`chown` biasa mengikuti symlink dan komponen jalur. Di sini:

- jalur dibuka komponen demi komponen dari `--root` (TAOS_HOME, tepercaya: dimiliki root-chain)
  dengan `O_NOFOLLOW` dan `dir_fd`; satu symlink di komponen mana pun = ditolak;
- SETIAP perubahan lewat file descriptor (`fchown`/`fchmod`) pada objek yang sudah dibuka dan
  diperiksa lewat `fstat`: berkas biasa atau folder, milik `--uid`, dan berkas HANYA dengan satu
  hardlink (`st_nlink == 1`); pohon ditelusuri dengan `os.fwalk` berbasis fd tanpa mengikuti link;
- nama tersembunyi (diawali `.`) tidak disentuh dan tidak ditelusuri;
- target yang ADA tetapi ditolak = pesan di stderr dan exit 1 (aksi `dir`/`file`/`handover`,
  kecuali `--lenient`); target yang tidak ada = diam, exit 0. Pohon melaporkan jumlah yang ditolak.

    share_tree.py --root R --uid U --gid G tree PATH...
    share_tree.py --root R --uid U [--gid G] [--mode 0750] dir PATH...   # bawaan 2750
    share_tree.py --root R --uid U [--gid G] [--mode 0600] [--lenient] file PATH...  # bawaan 0640
    share_tree.py --root R --uid U --to-uid D --to-gid G [--mode 0600] handover PATH...
"""

from __future__ import annotations

import argparse
import os
import stat
import sys

DIR_MODE = 0o2750
FILE_MODE = 0o640
HANDOVER_MODE = 0o600
BASE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
EXIT_REFUSED = 1
EXIT_USAGE = 2


class RefusedError(Exception):
    """Entri ada tetapi tidak boleh disentuh (symlink, bukan milik uid, hardlink, jenis salah)."""


def _warn(message: str) -> None:
    sys.stderr.write(f"share_tree: {message}\n")


def open_under(root_fd: int, rel: str, *, want_dir: bool) -> int:
    """fd untuk `rel` di bawah `root_fd`, tanpa mengikuti symlink di komponen mana pun.

    `FileNotFoundError` bila tidak ada; `RefusedError` bila ada tetapi tak bisa dibuka aman."""
    parts = [p for p in rel.split("/") if p]
    if any(p in {".", ".."} for p in parts):
        raise RefusedError("path escapes the trusted root")
    current = os.dup(root_fd)
    try:
        for index, name in enumerate(parts):
            last = index == len(parts) - 1
            flags = BASE_FLAGS | (os.O_DIRECTORY if (want_dir or not last) else 0)
            try:
                nxt = os.open(name, flags, dir_fd=current)
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise RefusedError(f"cannot open {name!r} safely ({exc.strerror})") from None
            os.close(current)
            current = nxt
        return current
    except BaseException:
        os.close(current)
        raise


def problem(fd: int, *, uid: int, want_dir: bool) -> str | None:
    """Alasan fd ini tidak boleh diubah, atau None."""
    info = os.fstat(fd)
    if want_dir and not stat.S_ISDIR(info.st_mode):
        return "not a directory"
    if not want_dir and not stat.S_ISREG(info.st_mode):
        return "not a regular file"
    if info.st_uid != uid:
        return f"owned by uid {info.st_uid}, expected {uid}"
    if not want_dir and info.st_nlink != 1:
        return "has more than one hard link"
    return None


def _set(fd: int, gid: int | None, mode: int | None) -> None:
    if gid is not None:
        os.fchown(fd, -1, gid)
    if mode is not None:
        os.fchmod(fd, mode)


def _root(root: str) -> int:
    return os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)


def _rel(root: str, path: str) -> str:
    rel = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
    if rel == ".." or rel.startswith("../"):
        raise RefusedError(f"{path} is outside {root}")
    return "" if rel == "." else rel


def share_one(  # noqa: PLR0913 - satu entri: akar, jalur, pemilik, grup, mode, jenis
    root: str,
    path: str,
    *,
    uid: int,
    gid: int | None,
    mode: int | None,
    want_dir: bool,
    lenient: bool = False,
) -> int:
    """0 = diubah atau tidak ada (atau dilewati bila `lenient`); 1 = ada tetapi ditolak."""
    root_fd = _root(root)
    try:
        fd = open_under(root_fd, _rel(root, path), want_dir=want_dir)
    except FileNotFoundError:
        return 0
    except RefusedError as exc:
        return _refuse(path, str(exc), lenient=lenient)
    finally:
        os.close(root_fd)
    try:
        why = problem(fd, uid=uid, want_dir=want_dir)
        if why is not None:
            return _refuse(path, why, lenient=lenient)
        _set(fd, gid, mode)
        return 0
    finally:
        os.close(fd)


def _refuse(path: str, why: str, *, lenient: bool) -> int:
    _warn(f"{'skipped' if lenient else 'REFUSED'} {path}: {why}")
    return 0 if lenient else EXIT_REFUSED


def handover(  # noqa: PLR0913 - akar, jalur, pemilik lama dan baru, mode
    root: str, path: str, *, uid: int, to_uid: int, to_gid: int, mode: int
) -> int:
    """Serahkan berkas milik `uid` (taos) ke `to_uid`/`to_gid`. Sudah milik `to_uid` = hanya
    pastikan mode. Selain itu (bukan berkas biasa, hardlink, pemilik lain) = ditolak."""
    root_fd = _root(root)
    try:
        fd = open_under(root_fd, _rel(root, path), want_dir=False)
    except FileNotFoundError:
        return 0
    except RefusedError as exc:
        return _refuse(path, str(exc), lenient=False)
    finally:
        os.close(root_fd)
    try:
        info = os.fstat(fd)
        why = _handover_problem(info, uid, to_uid)
        if why is not None:
            return _refuse(path, why, lenient=False)
        if info.st_uid != to_uid:  # sudah milik `to_uid` = hanya pastikan mode (idempoten)
            os.fchown(fd, to_uid, to_gid)
        os.fchmod(fd, mode)
        return 0
    finally:
        os.close(fd)


def _handover_problem(info: os.stat_result, uid: int, to_uid: int) -> str | None:
    if not stat.S_ISREG(info.st_mode):
        return "not a regular file"
    if info.st_nlink != 1:
        return "has more than one hard link"
    if info.st_uid not in {uid, to_uid}:
        return f"owned by uid {info.st_uid}"
    return None


def share_tree(root: str, top: str, *, uid: int, gid: int) -> int:
    """Folder `top` dan isinya (tanpa yang tersembunyi). Mengembalikan jumlah entri DITOLAK
    (symlink, bukan milik uid, hardlink, bukan berkas biasa); yang ditolak dilaporkan di stderr."""
    root_fd = _root(root)
    try:
        top_fd = open_under(root_fd, _rel(root, top), want_dir=True)
    except FileNotFoundError:
        return 0
    except RefusedError as exc:
        _warn(f"REFUSED {top}: {exc}")
        return 1
    finally:
        os.close(root_fd)
    refused = 0

    def on_error(exc: OSError) -> None:
        nonlocal refused
        refused += 1
        _warn(f"cannot read a folder under {top}: {exc.strerror}")

    try:
        for path, dirs, files, dir_fd in os.fwalk(
            ".", dir_fd=top_fd, follow_symlinks=False, onerror=on_error
        ):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            if _allowed(dir_fd, uid, want_dir=True, label=f"{top}/{path}"):
                _set(dir_fd, gid, DIR_MODE)
            else:
                refused += 1
            for name in files:
                if name.startswith("."):
                    continue
                refused += _entry(dir_fd, name, uid, gid, f"{top}/{path}/{name}")
    finally:
        os.close(top_fd)
    if refused:
        _warn(f"{refused} entr{'y' if refused == 1 else 'ies'} refused under {top}")
    return refused


def _allowed(fd: int, uid: int, *, want_dir: bool, label: str) -> bool:
    why = problem(fd, uid=uid, want_dir=want_dir)
    if why is not None:
        _warn(f"refused {label}: {why}")
    return why is None


def _entry(dir_fd: int, name: str, uid: int, gid: int, label: str) -> int:
    try:
        fd = os.open(name, BASE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:  # symlink (ELOOP), hilang saat balapan, dsb.
        _warn(f"refused {label}: {exc.strerror}")
        return 1
    try:
        if not _allowed(fd, uid, want_dir=False, label=label):
            return 1
        _set(fd, gid, FILE_MODE)
        return 0
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", required=True, help="akar tepercaya (TAOS_HOME)")
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--gid", type=int)
    parser.add_argument("--to-uid", type=int)
    parser.add_argument("--to-gid", type=int)
    parser.add_argument("--mode", type=lambda v: int(v, 8))
    parser.add_argument("--lenient", action="store_true")
    parser.add_argument("action", choices=("tree", "dir", "file", "handover"))
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    if args.action == "tree" and args.gid is None:
        parser.error("tree needs --gid")
    if args.action == "handover" and (args.to_uid is None or args.to_gid is None):
        parser.error("handover needs --to-uid and --to-gid")
    status = 0
    for path in args.paths:
        try:
            status |= _run(args, path)
        except RefusedError as exc:
            _warn(f"REFUSED {path}: {exc}")
            status |= EXIT_REFUSED
    return status


def _run(args: argparse.Namespace, path: str) -> int:
    if args.action == "tree":
        share_tree(args.root, path, uid=args.uid, gid=args.gid)  # ditolak = laporan, bukan gagal
        return 0
    if args.action == "handover":
        mode = args.mode if args.mode is not None else HANDOVER_MODE
        return handover(args.root, path, uid=args.uid, to_uid=args.to_uid, to_gid=args.to_gid,
                        mode=mode)  # fmt: skip
    want_dir = args.action == "dir"
    mode = args.mode if args.mode is not None else (DIR_MODE if want_dir else FILE_MODE)
    return share_one(args.root, path, uid=args.uid, gid=args.gid, mode=mode, want_dir=want_dir,
                     lenient=args.lenient)  # fmt: skip


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
