"""Bagian "Papan pipeline" di dashboard hanya-baca (B46 + B49): run, tugas, pemutus, usulan."""

import hashlib
import sqlite3
from pathlib import Path

import httpx
import pytest

from taos.dashboard.board import read_board
from taos.dashboard.collect import CollectOptions, collect_profile
from tests.integration.dashboard.seed import (
    FIXED_NOW,
    XSS_PROPOSAL,
    make_profile,
    seed_board,
    seed_journal,
)
from tests.integration.dashboard.test_server import _auth, serving


@pytest.fixture
def demo() -> Path:
    paths = make_profile("demo")
    seed_journal(paths)
    seed_board(paths)
    return paths.root


def test_page_shows_board_runs_tasks_breakers_and_proposal(demo: Path) -> None:
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    section = html[html.index("Papan pipeline") :]
    for expected in (
        "scan-brief",
        "brief-only",
        "schedule:x",
        "1h 30m",  # umur run pertama
        "10m",
        "failed",
        "1/3",  # percobaan / maksimum
        "child timed out",
        "analyst_brief: open",
        "USULAN, BUKAN ORDER",
    ):
        assert expected in section, expected


def test_proposal_and_trigger_are_escaped(demo: Path) -> None:
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    assert "<script>" not in html
    assert "<b>bold</b>" not in html
    assert "Watch BTC &lt;script&gt;alert(&quot;p&quot;)&lt;/script&gt; &amp; wait" in html
    assert "cli:&lt;b&gt;bold&lt;/b&gt;" in html


def test_proposal_is_never_labelled_as_an_order(demo: Path) -> None:
    view = collect_profile("demo", CollectOptions(), FIXED_NOW).board

    assert view.proposal == XSS_PROPOSAL
    assert view.proposal_label == "usulan, bukan order"
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text
    proposal = html[html.index("USULAN, BUKAN ORDER") - 200 :]
    assert "Order:" not in proposal
    assert "tidak ada yang dieksekusi" in proposal


def test_summary_json_includes_board(demo: Path) -> None:
    with serving(("demo",)) as url:
        profile = httpx.get(url + "/api/summary.json", headers=_auth()).json()["profiles"][0]

    board = profile["board"]
    assert board["available"] is True
    assert [r["name"] for r in board["runs"]] == ["brief-only", "scan-brief"]
    assert board["runs"][0]["age"] == "10m"
    assert board["proposal"] == XSS_PROPOSAL
    assert board["proposal_label"] == "usulan, bukan order"
    assert board["breakers"][0]["kind"] == "analyst_brief"
    assert {t["key"]: t["attempts"] for t in board["tasks"]}["ta1"] == "1/1"


def test_missing_state_db_renders_belum_ada_not_error(demo: Path) -> None:
    (demo / "state.db").unlink()
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text

    assert 'class="error"' not in html
    assert "1045.50" in html  # bagian lain profil tetap tampil
    assert "belum ada" in html[html.index("Papan pipeline") :]
    assert not (demo / "state.db").exists()  # dashboard tidak membuat DB


def test_unmigrated_state_db_renders_belum_ada_not_error(demo: Path) -> None:
    (demo / "state.db").unlink()
    sqlite3.connect(demo / "state.db").close()  # DB kosong: belum ada tabel papan
    digest = hashlib.sha256((demo / "state.db").read_bytes()).hexdigest()
    with serving(("demo",)) as url:
        html = httpx.get(url + "/", headers=_auth()).text
        api = httpx.get(url + "/api/summary.json", headers=_auth()).json()

    assert 'class="error"' not in html
    assert "belum ada" in html[html.index("Papan pipeline") :]
    assert api["profiles"][0]["board"]["available"] is False
    assert hashlib.sha256((demo / "state.db").read_bytes()).hexdigest() == digest


def test_locked_state_db_stays_inside_the_section(demo: Path) -> None:
    locker = sqlite3.connect(demo / "state.db", isolation_level=None)
    locker.execute("PRAGMA locking_mode = EXCLUSIVE")
    locker.execute("BEGIN EXCLUSIVE")
    locker.execute("DELETE FROM pipeline_edges")
    try:
        view = read_board(demo / "state.db", FIXED_NOW, timeout_s=0.2)
    finally:
        locker.execute("ROLLBACK")
        locker.close()

    assert view.available is False
    assert "locked" in view.note


def test_board_reader_never_writes(demo: Path) -> None:
    state = demo / "state.db"
    before = hashlib.sha256(state.read_bytes()).hexdigest(), state.stat().st_mtime_ns

    read_board(state, FIXED_NOW)

    assert (hashlib.sha256(state.read_bytes()).hexdigest(), state.stat().st_mtime_ns) == before
