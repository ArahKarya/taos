"""Jalur stop guardian yang tidak tersentuh skenario S8: watchdog tanpa stop, jam basi yang mundur,
penutupan gagal (kill switch + coba lagi), dan lupa-timer saat posisi hilang (NFR-05)."""

import sqlite3
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from taos.domain.types import PriceQuote
from tests.integration.oms.stack import SYMBOL, Stack, make_stack

D = Decimal
TIMEOUT_S = 10  # stop_attach_timeout_s di make_stack


def _events(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT event FROM guardian_events ORDER BY rowid")]


def _kill_events(conn: sqlite3.Connection) -> list[str]:
    return [r[0] for r in conn.execute("SELECT trigger FROM kill_switch_events ORDER BY rowid")]


def _qty(stack: Stack) -> Decimal:
    position = stack.journal.position("paper", SYMBOL)
    return position.qty if position else D(0)


def _strip_stop(stack: Stack) -> None:
    """Posisi tanpa harga stop sama sekali (mis. hasil impor rekonsiliasi), mode guardian."""
    position = stack.journal.position("paper", SYMBOL)
    assert position is not None
    with stack.journal.transaction() as conn:
        stack.journal.save_position(conn, replace(position, stop_price=None, stop_mode="guardian"))


def _quote_at(stack: Stack, bid: str, ask: str, age_s: float) -> PriceQuote:
    ts = stack.clock() - timedelta(seconds=age_s)
    return PriceQuote("paper", SYMBOL, D(bid), D(ask), (D(bid) + D(ask)) / 2, ts, ts)


def test_position_without_any_stop_is_closed_only_after_the_timeout(tmp_path: Path) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        assert stack.buy("0.05", stop="97.00").accepted
        _strip_stop(stack)

        stack.guardian.tick()  # timer mulai
        stack.clock.advance(TIMEOUT_S)
        stack.guardian.tick()  # tepat di batas: belum ditutup
        assert _qty(stack) > 0

        stack.clock.advance(1)
        stack.refresh()
        stack.guardian.tick()

        assert _qty(stack) == 0
        assert _events(stack.conn)[-2:] == ["triggered", "executed"]
    finally:
        stack.conn.close()


def test_late_stale_quote_moves_the_unprotected_clock_back(tmp_path: Path) -> None:
    # Timer dimulai saat feed kosong; kutipan yang datang belakangan tapi bertanggal lebih tua
    # membuktikan guardian sudah buta sejak kutipan itu, jadi batas waktunya dihitung dari sana.
    stack = make_stack(tmp_path, native_stop=False)
    try:
        assert stack.buy("0.05", stop="97.00").accepted
        stack.guardian_feed._quotes.clear()  # pyright: ignore[reportPrivateUsage]
        stack.guardian.tick()
        assert _qty(stack) > 0

        stack.clock.advance(2)
        stack.guardian_feed.set(_quote_at(stack, "99.99", "100.01", age_s=TIMEOUT_S + 5))
        stack.guardian.tick()

        assert _qty(stack) == 0  # 2 s sejak timer mulai, tapi 15 s sejak harga terakhir
        assert "executed" in _events(stack.conn)
    finally:
        stack.conn.close()


def test_failed_guardian_close_kills_once_and_retries_until_it_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        assert stack.buy("0.05", stop="97.00").accepted
        monkeypatch.setattr(stack.venue, "is_tradable", lambda _symbol: False)  # venue gangguan
        stack.set_price("96.90", "96.92")

        stack.guardian.tick()
        assert _qty(stack) > 0
        assert _events(stack.conn)[-2:] == ["triggered", "failed"]
        assert stack.killswitch.state().global_mode == "kill"

        stack.guardian.tick()  # masih gagal: dicoba lagi, kill switch tidak diaktifkan ulang
        assert _events(stack.conn)[-2:] == ["triggered", "failed"]
        assert _kill_events(stack.conn).count("stop_failure") == 1

        monkeypatch.undo()
        stack.refresh()
        stack.guardian.tick()  # origin guardian tetap boleh menutup walau kill aktif

        assert _qty(stack) == 0
        assert _events(stack.conn)[-1] == "executed"
    finally:
        stack.conn.close()


def test_failed_close_does_not_override_an_existing_panic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = make_stack(tmp_path, native_stop=False)
    try:
        assert stack.buy("0.05", stop="97.00").accepted
        stack.killswitch.activate(mode="panic", trigger="operator", actor="operator:cli")
        monkeypatch.setattr(stack.venue, "is_tradable", lambda _symbol: False)
        stack.set_price("96.90", "96.92")

        stack.guardian.tick()

        assert _events(stack.conn)[-1] == "failed"
        assert stack.killswitch.state().global_mode == "panic"  # tidak diturunkan ke kill
        assert "stop_failure" not in _kill_events(stack.conn)
    finally:
        stack.conn.close()


def test_timer_is_forgotten_once_the_position_is_gone(tmp_path: Path) -> None:
    # Timer lama tidak boleh menular ke posisi baru di simbol yang sama: posisi baru akan
    # langsung ditutup tanpa diberi waktu memasang stop.
    stack = make_stack(tmp_path, native_stop=False)
    try:
        assert stack.buy("0.05", stop="97.00").accepted
        _strip_stop(stack)
        stack.guardian.tick()  # timer mulai untuk posisi pertama
        stack.clock.advance(5)
        stack.refresh()
        assert stack.oms.close_position("paper", SYMBOL, origin="operator", reason="test")
        stack.guardian.tick()  # posisi hilang: timer dilupakan

        stack.clock.advance(TIMEOUT_S - 1)
        stack.refresh()
        assert stack.buy("0.05", stop="97.00").accepted
        _strip_stop(stack)
        stack.guardian.tick()  # 14 s sejak timer pertama, 0 s untuk posisi baru

        assert _qty(stack) > 0
    finally:
        stack.conn.close()
