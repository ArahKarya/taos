"""Pengetatan proses (review #133 H1b; review U4/U5 L7): tanpa core dump, tidak bisa di-ptrace.

`RLIMIT_CORE = 0` mencegah kunci ikut tertulis ke core dump. Di Linux, `PR_SET_DUMPABLE = 0`
juga menutup `/proc/<pid>/mem` dan ptrace dari proses lain milik user yang sama. Dipakai proses
`taos signer` dan daemon `taos run` (di bawah systemd). Hanya stdlib: aman diimpor signer.
"""

import ctypes
import resource
import sys

_PR_SET_DUMPABLE = 4


def harden_process() -> None:
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if sys.platform.startswith("linux"):
        _set_not_dumpable()


def _set_not_dumpable() -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise OSError(ctypes.get_errno(), "prctl(PR_SET_DUMPABLE, 0) failed")
