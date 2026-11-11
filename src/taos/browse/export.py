"""Tulis hasil pencarian ke CSV atau Parquet (FR-JRN-04).

Parquet memakai DuckDB yang sudah menjadi dependensi (cache OHLCV); semua kolom VARCHAR agar
Decimal tetap teks persis seperti di journal. File ditulis atomik (berkas sementara lalu rename)
dengan izin 600, karena isinya riwayat trading operator.
"""

import contextlib
import csv
import os
import tempfile
from pathlib import Path
from typing import Literal

import duckdb

from taos.browse.query import BrowseError, SearchResult

Format = Literal["csv", "parquet"]
FORMATS: tuple[Format, ...] = ("csv", "parquet")


def infer_format(out: Path, requested: str | None) -> Format:
    name = requested or ("parquet" if out.suffix.lower() == ".parquet" else "csv")
    for known in FORMATS:
        if name == known:
            return known
    raise BrowseError(f"--format must be one of {', '.join(FORMATS)}")


def write_export(result: SearchResult, out: Path, fmt: Format, *, force: bool = False) -> int:
    if out.exists() and not force:
        raise BrowseError(f"{out} already exists; pass --force to replace it")
    if not out.parent.is_dir():
        raise BrowseError(f"folder {out.parent} does not exist")
    handle, temp = tempfile.mkstemp(prefix=f".{out.name}.", dir=out.parent)
    os.close(handle)
    tmp = Path(temp)
    try:
        tmp.chmod(0o600)
        if fmt == "csv":
            _write_csv(result, tmp)
        else:
            _write_parquet(result, tmp)
        tmp.replace(out)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        raise
    return len(result.rows)


def _write_csv(result: SearchResult, path: Path) -> None:
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(result.columns)
        writer.writerows(result.rows)


def _write_parquet(result: SearchResult, path: Path) -> None:
    # Nama kolom berasal dari `kinds.KINDS` (literal), bukan input operator.
    columns = ", ".join(f'"{name}" VARCHAR' for name in result.columns)
    marks = ", ".join("?" for _ in result.columns)
    target = str(path).replace("'", "''")
    con = duckdb.connect()
    try:
        con.execute(f"CREATE TABLE export ({columns})")
        if result.rows:
            con.executemany(f"INSERT INTO export VALUES ({marks})", list(result.rows))  # noqa: S608
        con.execute(f"COPY export TO '{target}' (FORMAT PARQUET)")
    except duckdb.Error as exc:
        raise BrowseError(f"cannot write parquet: {exc}") from None
    finally:
        con.close()
