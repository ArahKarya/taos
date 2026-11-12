"""Pembungkus exec untuk proses anak backtest (review U3 M5).

Daemon multithread tidak boleh menjalankan kode Python di antara `fork` dan `exec`
(`preexec_fn` bisa deadlock pada lock yang dipegang thread lain saat fork). Karena itu daemon
meng-exec interpreter BARU dengan modul ini; di proses yang sudah bersih ini batas CPU, heap
(`RLIMIT_DATA`), dan nice dipasang, lalu proses diganti (`os.execv`) dengan perintah sebenarnya.

    python -m taos.webactions.child_limits <cpu_s> <memory_bytes> <nice> -- <argv...>
"""

import contextlib
import os
import resource
import sys

USAGE = "usage: child_limits <cpu_s> <memory_bytes> <nice> -- <argv...>"


def apply_limits(cpu_s: int, memory: int, nice: int) -> None:
    os.nice(nice)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s + 10))
    # RLIMIT_DATA, bukan RLIMIT_AS: DuckDB memesan ruang alamat virtual jauh di atas pemakaian
    # nyata dan segfault di bawah RLIMIT_AS 1,5 GiB (gladi Linux); DATA tetap membatasi heap.
    # macOS bisa menolak batas ini; di Linux (Pi) batas ini berlaku.
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_DATA, (memory, memory))


def main(args: list[str]) -> int:
    if len(args) < 5 or args[3] != "--" or not all(a.isascii() and a.isdigit() for a in args[:3]):
        sys.stderr.write(USAGE + "\n")
        return 2
    apply_limits(int(args[0]), int(args[1]), int(args[2]))
    command = args[4:]
    os.execv(command[0], command)  # noqa: S606 - argv tervalidasi daemon, tanpa shell
    return 127  # pragma: no cover - execv tidak kembali


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
