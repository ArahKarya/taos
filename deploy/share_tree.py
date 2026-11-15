#!/usr/bin/env python3
"""Pengubah izin yang aman symlink untuk `provision-dashboard-user.sh` (berjalan sebagai ROOT).

Pohon yang dibagikan dimiliki user daemon (`taos`), yang bisa menukar entri dengan symlink kapan
saja. `chmod`/`chgrp` biasa mengikuti symlink (dan komponen jalur) sehingga bisa diarahkan ke
berkas root. Di sini SETIAP perubahan lewat file descriptor yang dibuka dengan `O_NOFOLLOW`
relatif terhadap folder induk yang juga sudah berupa fd (`os.fwalk`, tanpa mengikuti link):

- entri yang bukan berkas biasa/folder, atau bukan milik `--uid`, dilewati (mis. symlink, soket,
  berkas root yang di-hardlink);
- `fchown`/`fchmod` bekerja pada objek yang sudah dibuka, jadi tukar-ganti setelah itu tak berarti;
- nama tersembunyi (diawali `.`) tidak disentuh dan tidak ditelusuri.

    share_tree.py --uid U --gid G tree PATH...            # folder 2750, berkas 0640 (rekursif)
    share_tree.py --uid U [--gid G] [--mode 0750] dir PATH...    # satu folder (bawaan 2750)
    share_tree.py --uid U [--gid G] [--mode 0600] file PATH...   # satu berkas (bawaan 0640)
"""

from __future__ import annotations

import argparse
import os
import stat
import sys

DIR_MODE = 0o2750
FILE_MODE = 0o640
OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _open(name: str, dir_fd: int | None) -> int | None:
    """fd untuk `name` tanpa mengikuti symlink; None bila tak bisa dibuka (dilewati)."""
    try:
        return os.open(name, OPEN_FLAGS, dir_fd=dir_fd)
    except OSError:
        return None


def _apply(fd: int, *, uid: int, gid: int | None, mode: int | None, want_dir: bool) -> bool:
    info = os.fstat(fd)
    kind_ok = stat.S_ISDIR(info.st_mode) if want_dir else stat.S_ISREG(info.st_mode)
    if not kind_ok or info.st_uid != uid:
        return False
    if gid is not None:
        os.fchown(fd, -1, gid)
    if mode is not None:
        os.fchmod(fd, mode)
    return True


def share_one(path: str, *, uid: int, gid: int | None, mode: int | None, want_dir: bool) -> bool:
    fd = _open(path, None)
    if fd is None:
        return False
    try:
        return _apply(fd, uid=uid, gid=gid, mode=mode, want_dir=want_dir)
    finally:
        os.close(fd)


def share_tree(top: str, *, uid: int, gid: int) -> int:
    """Folder `top` dan isinya (tanpa yang tersembunyi); jumlah entri yang diubah."""
    changed = 0
    root_fd = _open(top, None)
    if root_fd is None:
        return 0
    os.close(root_fd)
    for _path, dirs, files, dir_fd in os.fwalk(top, follow_symlinks=False):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        changed += _apply(dir_fd, uid=uid, gid=gid, mode=DIR_MODE, want_dir=True)
        for name in files:
            if name.startswith("."):
                continue
            fd = _open(name, dir_fd)
            if fd is None:
                continue
            try:
                changed += _apply(fd, uid=uid, gid=gid, mode=FILE_MODE, want_dir=False)
            finally:
                os.close(fd)
    return changed


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--uid", type=int, required=True)
    parser.add_argument("--gid", type=int)
    parser.add_argument("--mode", type=lambda v: int(v, 8))
    parser.add_argument("action", choices=("tree", "dir", "file"))
    parser.add_argument("paths", nargs="+")
    args = parser.parse_args(argv)
    if args.action == "tree" and args.gid is None:
        parser.error("tree needs --gid")
    for path in args.paths:
        if args.action == "tree":
            share_tree(path, uid=args.uid, gid=args.gid)
            continue
        want_dir = args.action == "dir"
        mode = args.mode if args.mode is not None else (DIR_MODE if want_dir else FILE_MODE)
        share_one(path, uid=args.uid, gid=args.gid, mode=mode, want_dir=want_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
