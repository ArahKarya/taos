"""Grup CLI `taos journal` (FR-CLI-01): `search` dan `export`, keduanya hanya baca."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated

import typer

from taos.browse.export import infer_format, write_export
from taos.browse.kinds import KINDS
from taos.browse.query import DEFAULT_LIMIT, MAX_LIMIT, BrowseError, JournalQuery, search
from taos.browse.query import iso_utc as _iso

journal_app = typer.Typer(help="Cari dan ekspor journal (hanya baca; aman saat taos run jalan).")

_KIND_HELP = f"Jenis data: {'|'.join(KINDS)}."
ProfileOption = Annotated[str, typer.Option("--profile", "-p", help="Nama profil.")]
KindOption = Annotated[str, typer.Option("--kind", help=_KIND_HELP)]
SymbolOption = Annotated[str | None, typer.Option("--symbol", help="Mis. BTC/USDT.")]
StrategyOption = Annotated[str | None, typer.Option("--strategy", help="Nama strategi.")]
FromOption = Annotated[str | None, typer.Option("--from", help="Mulai, YYYY-MM-DD atau ISO (UTC).")]
ToOption = Annotated[
    str | None,
    typer.Option("--to", help="Sampai, YYYY-MM-DD (hari itu ikut) atau ISO (eksklusif)."),
]
TextOption = Annotated[str | None, typer.Option("--text", help="Teks (tanpa beda huruf besar).")]


def _bound(value: str | None, option: str, *, end: bool) -> datetime | None:
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(_iso(value))
    except ValueError:
        raise BrowseError(f"{option}: expected YYYY-MM-DD or an ISO time, got {value!r}") from None
    # Tanggal saja untuk --to berarti sampai akhir hari itu.
    date_only = len(value) == len("YYYY-MM-DD")
    return parsed + timedelta(days=1) if end and date_only else parsed


def _fail(exc: BrowseError) -> typer.Exit:
    typer.echo(f"Error: {exc}")
    return typer.Exit(1)


@journal_app.command("search")
def search_command(  # noqa: PLR0913, PLR0917 - satu argumen per opsi CLI
    profile: ProfileOption,
    kind: KindOption = "orders",
    symbol: SymbolOption = None,
    strategy: StrategyOption = None,
    since: FromOption = None,
    until: ToOption = None,
    text: TextOption = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=MAX_LIMIT)] = DEFAULT_LIMIT,
    as_json: Annotated[bool, typer.Option("--json", help="Keluaran JSON.")] = False,
) -> None:
    """Baris journal terbaru yang cocok (urut waktu), tanpa rahasia."""
    try:
        query = JournalQuery(profile, kind, symbol, strategy, _bound(since, "--from", end=False),
                             _bound(until, "--to", end=True), text, limit)  # fmt: skip
        result = search(query)
    except BrowseError as exc:
        raise _fail(exc) from None
    records = [dict(zip(result.columns, row, strict=True)) for row in result.rows]
    if as_json:
        typer.echo(json.dumps(records, ensure_ascii=False, indent=2))
        return
    for record in records:
        typer.echo("  ".join(f"{key}={value}" for key, value in record.items() if value != ""))
    typer.echo(
        f"{len(records)} {kind} row(s)" + (" (limit reached)" if len(records) == limit else "")
    )


@journal_app.command("export")
def export_command(  # noqa: PLR0913, PLR0917 - satu argumen per opsi CLI
    profile: ProfileOption,
    kind: KindOption,
    out: Annotated[Path, typer.Option("--out", help="Berkas tujuan (.csv atau .parquet).")],
    since: FromOption = None,
    until: ToOption = None,
    symbol: SymbolOption = None,
    strategy: StrategyOption = None,
    fmt: Annotated[
        str | None, typer.Option("--format", help="csv|parquet (default: ekstensi).")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Timpa berkas yang sudah ada.")] = False,
) -> None:
    """Ekspor semua baris periode itu: Decimal sebagai teks, waktu ISO UTC, kolom stabil."""
    try:
        chosen = infer_format(out, fmt)
        query = JournalQuery(profile, kind, symbol, strategy, _bound(since, "--from", end=False),
                             _bound(until, "--to", end=True), None, None)  # fmt: skip
        count = write_export(search(query), out, chosen, force=force)
    except BrowseError as exc:
        raise _fail(exc) from None
    typer.echo(f"Wrote {count} {kind} row(s) to {out} ({chosen})")
