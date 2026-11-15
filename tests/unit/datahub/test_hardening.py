"""Temuan review keamanan Data Hub: jam server, ban/cooldown, tenggat unduhan, parser, DuckDB
terkunci, single-flight, nama berkas, ekspor aman."""

import os
import threading
import time
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import duckdb
import httpx
import pytest
from typer.testing import CliRunner

from taos.cli import app
from taos.dashboard.api_data import CoverageCache
from taos.datahub import cli as hub_cli
from taos.datahub import cooldown
from taos.datahub import coverage as coverage_module
from taos.datahub.archive import MAX_LINE_CHARS, parse_klines
from taos.datahub.coverage import scan_coverage, series_files
from taos.datahub.errors import (
    ArchiveBanError,
    ArchiveError,
    BanError,
    CooldownError,
    DataHubError,
    DataIntegrityError,
)
from taos.datahub.export import export_csv
from taos.datahub.fetch import ArchiveClient
from taos.datahub.names import Month, to_ms
from taos.datahub.rows import Row
from taos.datahub.runner import Progress, SyncerFactory, SyncPlan, run_sync
from taos.datahub.store import HubStore, connect
from taos.datahub.sync import Event, Syncer
from taos.datahub.targets import Target
from taos.marketdata.binance_public import BinancePublicSource
from taos.marketdata.source import RateLimitedError
from tests.unit.datahub.fakes import HOUR_MS, NOW, FakeArchives, FakeRest, bad_checksum, hour_csv
from tests.unit.datahub.helpers import MINUTE_MS, checksum_file, make_zip, ms_of

SYMBOL = "BTC/USDT"
FIRST = ms_of(2024, 1, 5)
LAST_OPEN = ms_of(2024, 3, 10, 12)
JAN, FEB, MAR = Month(2024, 1), Month(2024, 2), Month(2024, 3)
D = Decimal


def _rest() -> FakeRest:
    rest = FakeRest()
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN)
    return rest


def _archives() -> FakeArchives:
    return FakeArchives(
        {
            (False, "2024-01"): hour_csv(FIRST, 27 * 24),
            (False, "2024-02"): hour_csv(ms_of(2024, 2), 29 * 24),
        }
    )


@pytest.fixture
def store(tmp_path: Path) -> HubStore:
    return HubStore(tmp_path / "market")


def _syncer(store: HubStore, archives: FakeArchives, rest: FakeRest, **kw: object) -> Syncer:
    return Syncer(store, archives, rest, clock=lambda: NOW, **kw)  # type: ignore[arg-type]


# --- M1: jam server, ekor diambil ulang ---------------------------------------------------


def test_a_fast_local_clock_cannot_persist_a_candle_the_server_has_not_closed(
    store: HubStore,
) -> None:
    rest = _rest()
    rest.now = NOW + timedelta(hours=3)  # klaim `closed` dari jam lokal yang maju 3 jam
    rest.server_now = NOW  # jam server sebenarnya
    ahead = NOW + timedelta(hours=3)
    Syncer(store, _archives(), rest, clock=lambda: ahead).sync(SYMBOL, "1h")
    times = [r.open_ms for r in store.read_month_rows("binance", SYMBOL, "1h", MAR)]
    assert times[-1] == LAST_OPEN - HOUR_MS  # 11:00: candle terakhir yang tertutup di SERVER


def test_candle_closing_within_the_safety_margin_is_not_stored(store: HubStore) -> None:
    rest = _rest()
    rest.server_now = datetime(2024, 3, 10, 12, 0, 1, tzinfo=UTC)  # 1 dtk setelah tutup 11:00
    rest.now = NOW
    _syncer(store, _archives(), rest).sync(SYMBOL, "1h")
    times = [r.open_ms for r in store.read_month_rows("binance", SYMBOL, "1h", MAR)]
    assert times[-1] == LAST_OPEN - 2 * HOUR_MS  # margin 2 dtk: 11:00 belum dianggap tertutup


def test_a_previously_stored_wrong_tail_candle_is_overwritten_on_the_next_refresh(
    store: HubStore,
) -> None:
    _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    rows = store.read_month_rows("binance", SYMBOL, "1h", MAR)
    bad = Row(rows[-1].open_ms, D(100), D(1000), D(99), D(999), D(1))  # candle sebagian/salah
    store.write_month("binance", SYMBOL, "1h", MAR, [*rows[:-1], bad], seal=None)
    _syncer(store, _archives(), _rest()).sync(SYMBOL, "1h")
    assert store.read_month_rows("binance", SYMBOL, "1h", MAR)[-1].close == D(101)


# --- M2: ban, Retry-After, cooldown -------------------------------------------------------


def test_rest_rate_limit_aborts_the_run_as_a_ban_with_retry_after(store: HubStore) -> None:
    rest = _rest()
    rest.ban_status = 429
    with pytest.raises(BanError) as caught:
        _syncer(store, _archives(), rest).sync(SYMBOL, "1h")
    assert caught.value.status == 429
    assert caught.value.retry_after_s == 600


def test_archive_403_aborts_the_run_and_stops_requesting(store: HubStore) -> None:
    ban = ArchiveBanError("archive server returned 403", retry_after_s=None, status=403)
    archives = FakeArchives({(False, "2024-01"): ban, (False, "2024-02"): hour_csv(0, 1)})
    with pytest.raises(BanError):
        _syncer(store, archives, _rest()).sync(SYMBOL, "1h")
    assert archives.calls == [(False, "2024-01")]  # tidak lanjut ke bulan berikutnya


def test_a_ban_in_the_middle_keeps_what_was_already_written(store: HubStore) -> None:
    class BanAfterProbe(FakeRest):
        def candles(self, *a: object, **k: object):  # type: ignore[no-untyped-def]
            if len([c for c in self.calls if c[0] != "server"]) >= 1:
                self.ban_status = 429
            return super().candles(*a, **k)  # type: ignore[arg-type]

    rest = BanAfterProbe()
    rest.add(SYMBOL, "1h", FIRST, LAST_OPEN)
    with pytest.raises(BanError):
        _syncer(store, _archives(), rest).sync(SYMBOL, "1h")
    assert JAN in store.month_infos("binance", SYMBOL, "1h")  # arsip yang sah tetap tersimpan


def _banning_factory(status: int) -> SyncerFactory:
    def factory(store: HubStore, progress: Progress | None) -> Syncer:
        rest = _rest()
        rest.ban_status = status
        return _syncer(store, _archives(), rest)

    return factory


def test_runner_records_a_cooldown_that_blocks_the_next_run_without_any_request(
    tmp_path: Path,
) -> None:
    clock = [NOW]
    target = Target("binance", SYMBOL, ("1h",))
    calls: list[int] = []

    def counting(store: HubStore, progress: Progress | None) -> Syncer:
        calls.append(1)
        return _banning_factory(429)(store, progress)

    plan = SyncPlan((target,))
    root = tmp_path / "market"
    with pytest.raises(BanError):
        run_sync(plan, root=root, factory=counting, clock=lambda: clock[0])
    until = cooldown.active_until(root, NOW)
    assert until == to_ms(NOW) + 600_000  # Retry-After 600 s > bawaan 429 (300 s)
    with pytest.raises(CooldownError) as blocked:
        run_sync(plan, root=root, factory=counting, clock=lambda: NOW + timedelta(minutes=5))
    assert blocked.value.until_ms == until
    assert calls == [1]  # run kedua tidak membuat Syncer, apalagi permintaan
    after = NOW + timedelta(minutes=11)
    with pytest.raises(BanError):  # cooldown habis: boleh mencoba lagi (lalu kena ban lagi)
        run_sync(plan, root=root, factory=counting, clock=lambda: after)
    assert calls == [1, 1]


def test_default_cooldowns_and_cap() -> None:
    def err(status: int, retry: int | None) -> BanError:
        return BanError("x", retry_after_s=retry, status=status)

    assert cooldown.cooldown_seconds(err(429, None)) == cooldown.DEFAULT_429_S
    assert cooldown.cooldown_seconds(err(418, None)) == cooldown.DEFAULT_BAN_S
    assert cooldown.cooldown_seconds(err(403, 7200)) == 7200
    assert cooldown.cooldown_seconds(err(429, 10**9)) == cooldown.MAX_S


def test_cooldown_file_is_private_atomic_and_tolerates_garbage(tmp_path: Path) -> None:
    root = tmp_path / "market"
    cooldown.record(root, BanError("x", retry_after_s=None, status=418), NOW)
    path = root / cooldown.NAME
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in root.iterdir() if p.name != cooldown.NAME] == []
    path.write_text("not a number")
    assert cooldown.active_until(root, NOW) is None  # rusak = tak ada cooldown


def test_cli_exits_4_on_ban_and_while_cooling_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TAOS_HOME", str(tmp_path))
    from functools import partial  # noqa: PLC0415

    monkeypatch.setattr(
        hub_cli, "run_sync", partial(run_sync, factory=_banning_factory(418), clock=lambda: NOW)
    )
    args = ["data", "backfill", "--symbol", SYMBOL, "--timeframe", "1h"]
    first = CliRunner().invoke(app, args)
    assert first.exit_code == hub_cli.EXIT_COOLDOWN
    assert "back off" in first.output
    second = CliRunner().invoke(app, args)
    assert second.exit_code == hub_cli.EXIT_COOLDOWN
    assert "cooling down until" in second.output


def _transport(status: int, headers: dict[str, str], hits: list[str]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.path)
        return httpx.Response(status, headers=headers, json={"msg": "slow down"})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_binance_client_honors_retry_after_and_can_refuse_to_retry() -> None:
    hits: list[str] = []
    source = BinancePublicSource(
        client=_transport(429, {"retry-after": "42"}, hits),
        sleep=lambda _s: None,
        retry_rate_limited=False,
    )
    with pytest.raises(RateLimitedError) as caught:
        source.candles(SYMBOL, "1h")
    assert (caught.value.status, caught.value.retry_after_s) == (429, 42)
    assert len(hits) == 1  # tanpa percobaan ulang tak bertempo

    again: list[str] = []
    trading = BinancePublicSource(
        client=_transport(429, {}, again), sleep=lambda _s: None
    )  # perilaku feed trading tetap: coba ulang
    with pytest.raises(RateLimitedError):
        trading.candles(SYMBOL, "1h")
    assert len(again) == 3


def test_binance_server_time_is_read_from_the_exchange_not_the_local_clock() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"serverTime": 1710072000123})

    source = BinancePublicSource(client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert source.server_time() == datetime(2024, 3, 10, 12, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize("status", [403, 418, 429])
def test_archive_ban_statuses_are_not_retried(status: int) -> None:
    hits: list[str] = []
    client = ArchiveClient(
        base_url="https://archive.test",
        client=_transport(status, {"retry-after": "30"}, hits),
        sleep=lambda _s: None,
    )
    with pytest.raises(ArchiveBanError) as caught:
        client.fetch_csv(SYMBOL, "1m", "2024-01", daily=False)
    assert caught.value.status == status
    assert caught.value.retry_after_s == 30
    assert len(hits) == 1


# --- L7: tenggat total unduhan ------------------------------------------------------------


def test_a_slow_trickle_download_hits_the_total_deadline() -> None:
    name = "BTCUSDT-1m-2024-01"
    data = make_zip(f"{name}.csv", b"x" * 100)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".CHECKSUM"):
            return httpx.Response(200, content=checksum_file(data, f"{name}.zip"))
        return httpx.Response(200, content=data)

    ticks = iter(range(0, 10_000, 100))  # tiap chunk "memakan" 100 dtk
    client = ArchiveClient(
        base_url="https://archive.test",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        monotonic=lambda: float(next(ticks)),
        deadline_s=50,
    )
    with pytest.raises(ArchiveError, match="time limit"):
        client.fetch_csv(SYMBOL, "1m", "2024-01", daily=False)


# --- L3: parser dan bulan beracun ---------------------------------------------------------


def _window() -> tuple[int, int]:
    return Month(2024, 1).span()


def test_parser_rejects_overlong_lines_too_many_rows_and_non_ascii() -> None:
    long_line = ("1," * MAX_LINE_CHARS + "1\n").encode()
    with pytest.raises(DataIntegrityError, match="too long"):
        parse_klines(long_line, "1m", _window())
    start, end = _window()
    capacity = (end - start) // MINUTE_MS + 1
    flood = ("\n".join(["1,1,1,1,1,1"] * (capacity + 10))).encode()
    with pytest.raises(DataIntegrityError, match="more rows"):
        parse_klines(flood, "1m", _window())
    with pytest.raises(DataIntegrityError, match="ASCII"):
        parse_klines("1,é\n".encode(), "1m", _window())


@pytest.mark.parametrize("blob", [b"\x00" * 50, b"1\r1\r1\r", b"9" * 400 + b",1,1,1,1,1\n"])
def test_parser_turns_any_garbage_into_integrity_errors(blob: bytes) -> None:
    with pytest.raises(DataIntegrityError):
        parse_klines(blob, "1m", _window())


def test_a_poisoned_month_is_skipped_and_reported_while_the_rest_continues(
    store: HubStore,
) -> None:
    rest = _rest()
    rest.poison = {ms_of(2024, 2, 5)}  # REST memberi harga > 8 desimal pada Februari
    archives = FakeArchives(
        {(False, "2024-01"): hour_csv(FIRST, 27 * 24), (False, "2024-02"): bad_checksum()}
    )
    events: list[Event] = []
    result = Syncer(store, archives, rest, clock=lambda: NOW, progress=events.append).sync(
        SYMBOL, "1h"
    )
    assert result.status == "error"
    assert result.error == "integrity"
    feb = [e for e in events if e.month == "2024-02"]
    assert feb[-1].status == "failed"
    infos = store.month_infos("binance", SYMBOL, "1h")
    assert JAN in infos
    assert MAR in infos  # bulan sesudah yang beracun tetap diproses
    assert FEB not in infos  # bulan beracun tidak menulis apa pun


def test_a_poisoned_series_does_not_starve_the_next_series(tmp_path: Path) -> None:
    def factory(store: HubStore, progress: object) -> Syncer:
        rest = FakeRest()
        rest.add(SYMBOL, "1h", FIRST, LAST_OPEN)
        rest.add(SYMBOL, "1d", ms_of(2024, 1, 5), ms_of(2024, 3, 10))
        rest.poison = {FIRST + 3 * HOUR_MS}  # hanya seri 1h yang beracun
        archives = FakeArchives({(False, "2024-01"): bad_checksum()})
        return Syncer(store, archives, rest, clock=lambda: NOW)

    results = run_sync(
        SyncPlan((Target("binance", SYMBOL, ("1h", "1d")),)), root=tmp_path / "m", factory=factory
    )
    by_tf = {r.timeframe: r for r in results}
    assert by_tf["1h"].status == "error"
    assert by_tf["1d"].rows_written > 0


# --- L1, L2, L6: DuckDB terkunci, single-flight, nama berkas -----------------------------


def test_duckdb_connection_is_locked_down() -> None:
    conn = connect("256MB")
    values = conn.execute(
        "SELECT current_setting('autoinstall_known_extensions'),"
        " current_setting('autoload_known_extensions'),"
        " current_setting('allow_community_extensions'), current_setting('lock_configuration'),"
        " current_setting('threads')"
    ).fetchone()
    assert values == (False, False, False, True, 1)
    limit = conn.execute("SELECT current_setting('memory_limit')").fetchone()
    assert limit is not None
    assert str(limit[0]).startswith("244")  # 256MB = 244.1 MiB
    for statement in ("SET memory_limit='8GB'", "SET autoload_known_extensions=true"):
        with pytest.raises(duckdb.Error):
            conn.execute(statement)
    with pytest.raises(DataHubError):
        connect("lots")
    conn.close()


def test_coverage_uses_the_reader_memory_limit(
    store: HubStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write_month(
        "binance", SYMBOL, "1h", JAN, [Row(ms_of(2024, 1), D(1), D(2), D(1), D(2), D(1))], seal=None
    )
    seen: list[str] = []
    real = coverage_module.connect

    def spy(limit: str = "512MB") -> duckdb.DuckDBPyConnection:
        seen.append(limit)
        return real(limit)

    monkeypatch.setattr(coverage_module, "connect", spy)
    scan_coverage(store.root, memory_limit="256MB")
    assert seen == ["256MB"]


def test_single_flight_builds_the_coverage_once_for_a_burst_of_requests() -> None:
    cache = CoverageCache(ttl_s=60)
    builds: list[int] = []
    gate = threading.Event()

    def build() -> dict[str, object]:
        builds.append(1)
        gate.wait(2)
        return {"ok": True}

    results: list[object] = []
    threads = [
        threading.Thread(target=lambda: results.append(cache.get(("p", "/x"), build)))
        for _ in range(12)
    ]
    for t in threads:
        t.start()
    time.sleep(0.2)
    gate.set()
    for t in threads:
        t.join(5)
    assert builds == [1]
    assert len(results) == 12


def test_the_series_list_is_sliced_before_any_parquet_is_opened(
    store: HubStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    for symbol in ("AAA/USDT", "BBB/USDT", "CCC/USDT"):
        store.write_month(
            "binance",
            symbol,
            "1h",
            JAN,
            [Row(ms_of(2024, 1), D(1), D(2), D(1), D(2), D(1))],
            seal=None,
        )
    opened: list[str] = []
    real = coverage_module._series  # pyright: ignore[reportPrivateUsage]

    def spy(source: str, symbol: str, *rest: object) -> object:
        opened.append(symbol)
        return real(source, symbol, *rest)  # type: ignore[arg-type]

    monkeypatch.setattr(coverage_module, "_series", spy)
    found = scan_coverage(store.root, limit=2)
    assert [s.symbol for s in found] == ["AAA/USDT", "BBB/USDT"]
    assert opened == ["AAA/USDT", "BBB/USDT"]  # CCC tidak pernah dibuka


def test_only_validated_month_names_ever_reach_duckdb(store: HubStore) -> None:
    path = store.write_month(
        "binance", SYMBOL, "1h", JAN, [Row(ms_of(2024, 1), D(1), D(2), D(1), D(2), D(1))], seal=None
    )
    for name in (
        "[a-z]*.parquet",
        "2024-1.parquet",
        "*.parquet",
        "2024-01.parquet.bak",
        "x.parquet",
    ):
        (path.parent / name).write_bytes(b"junk")
    files = series_files(store.root, "binance", SYMBOL, "1h")
    assert [p.name for p in files] == ["2024-01.parquet"]
    assert scan_coverage(store.root)[0].candles == 1  # tak ada glob liar yang ikut terbaca


# --- L5: ekspor aman ----------------------------------------------------------------------


def _filled(store: HubStore) -> None:
    store.write_month(
        "binance", SYMBOL, "1h", JAN, [Row(ms_of(2024, 1), D(1), D(2), D(1), D(2), D(1))], seal=None
    )


def test_export_file_is_private_and_never_overwrites_without_force(
    store: HubStore, tmp_path: Path
) -> None:
    _filled(store)
    out = tmp_path / "out.csv"
    window = (datetime(2024, 1, 1, tzinfo=UTC), datetime(2024, 2, 1, tzinfo=UTC))
    export_csv(store, "binance", SYMBOL, "1h", start=window[0], end=window[1], path=out)
    assert out.stat().st_mode & 0o777 == 0o600
    with pytest.raises(DataHubError):
        export_csv(store, "binance", SYMBOL, "1h", start=window[0], end=window[1], path=out)


def test_export_no_force_is_atomic_against_a_file_that_appears_late(
    store: HubStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Berkas muncul SETELAH cek `exists()` (balapan): `link` gagal, isi tidak tertimpa."""
    _filled(store)
    out = tmp_path / "out.csv"
    real_exists = Path.exists

    def late(self: Path) -> bool:
        if self == out:
            out.write_text("precious")  # penyerang/proses lain membuatnya tepat setelah cek
            return False
        return real_exists(self)

    monkeypatch.setattr(Path, "exists", late)
    with pytest.raises(DataHubError):
        export_csv(store, "binance", SYMBOL, "1h", path=out, start=datetime(2024, 1, 1, tzinfo=UTC),
                   end=datetime(2024, 2, 1, tzinfo=UTC))  # fmt: skip
    monkeypatch.undo()
    assert out.read_text() == "precious"
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_export_temp_file_refuses_a_planted_symlink(
    store: HubStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _filled(store)
    target = tmp_path / "victim"
    target.write_text("keep")
    out = tmp_path / "out.csv"
    monkeypatch.setattr("taos.datahub.export.secrets.token_hex", lambda _n: "fixed")
    (tmp_path / f".out.csv.tmp-{os.getpid()}-fixed").symlink_to(target)
    with pytest.raises(OSError):  # noqa: PT011 - O_EXCL|O_NOFOLLOW: FileExistsError
        export_csv(store, "binance", SYMBOL, "1h", path=out, start=datetime(2024, 1, 1, tzinfo=UTC),
                   end=datetime(2024, 2, 1, tzinfo=UTC))  # fmt: skip
    assert target.read_text() == "keep"
