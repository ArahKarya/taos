"""Fixture sintetis Data Hub: CSV kline kecil, zip, dan berkas .CHECKSUM. Tanpa jaringan."""

import hashlib
import io
import zipfile
from datetime import UTC, datetime

MINUTE_MS = 60_000


def ms_of(year: int, month: int, day: int = 1, hour: int = 0, minute: int = 0) -> int:
    moment = datetime(year, month, day, hour, minute, tzinfo=UTC)
    return int(moment.timestamp()) * 1000


def kline_row(
    open_ms: int, close: str = "101", *, micro: bool = False, step_ms: int = MINUTE_MS
) -> str:
    stamp = open_ms * 1000 if micro else open_ms
    stamp_close = (open_ms + step_ms - 1) * (1000 if micro else 1)
    return f"{stamp},100.00,102.50,99.50,{close},12.5,{stamp_close},1250.0,10,5.0,500.0,0"


def csv_text(rows: list[str], *, header: bool = False) -> bytes:
    head = ["open_time,open,high,low,close,volume,close_time,qv,n,tb,tq,ignore"] if header else []
    return ("\n".join([*head, *rows]) + "\n").encode()


def make_zip(member: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(member, data)
    return buffer.getvalue()


def checksum_file(zip_bytes: bytes, name: str) -> bytes:
    return f"{hashlib.sha256(zip_bytes).hexdigest()}  {name}\n".encode()
