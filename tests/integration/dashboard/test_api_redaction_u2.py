"""Setiap probe review U2 (M1-M3) ditanam di log, ekor stream, audit, dan strategy-errors; tidak
satu pun nilai rahasianya keluar dari API."""

import json
import threading
import time
from collections.abc import Iterator

import httpx
import pytest

from taos.config.profile import ProfilePaths
from taos.dashboard.app import DashboardApp
from taos.dashboard.daemon import DaemonReader
from taos.dashboard.server import make_server
from taos.dashboard.stream import StreamSettings
from taos.journal import db
from tests.integration.dashboard.api_seed import fake_daemon
from tests.integration.dashboard.seed import FIXED_NOW, TOKEN, make_profile
from tests.integration.dashboard.u2_seed import seed_u2
from tests.unit.obs.test_redaction_linear import PROBES

AUTH = {"Authorization": f"Bearer {TOKEN}"}
PROBE_LIST = sorted(PROBES)


def _log_lines() -> str:
    return "".join(
        f"2026-11-11 11:59:{i % 60:02d},000 ERROR taos.oms [-] probe {p}\n"
        for i, p in enumerate(PROBE_LIST)
    )


def _plant(paths: ProfilePaths) -> None:
    (paths.logs / "taos.log").write_text(_log_lines(), encoding="utf-8")
    conn = db.open_database(paths.trades_db, "trades")
    try:
        with db.transaction(conn):
            for i, probe in enumerate(PROBE_LIST):
                tx = f"probe-tx-{i}"
                conn.execute(
                    "INSERT INTO tx_fees (venue, tx_id, symbol, native_asset, at, recorded_at)"
                    " VALUES ('paper', ?, 'BTC/USDT', 'SOL', ?, ?)",
                    (tx, FIXED_NOW.isoformat(), FIXED_NOW.isoformat()),
                )
                conn.execute(
                    "INSERT INTO tx_fee_waivers VALUES ('paper', ?, 'operator', ?, ?)",
                    (tx, probe, FIXED_NOW.isoformat()),
                )
    finally:
        conn.close()
    for i, probe in enumerate(PROBE_LIST):
        folder = paths.skills / f"probe{i}"
        folder.mkdir()
        (folder / "SKILL.md").write_text(f"---\nname: [{probe}\n---\n", encoding="utf-8")


@pytest.fixture
def served() -> Iterator[tuple[str, ProfilePaths]]:
    paths = make_profile("demo")
    seed_u2(paths)
    _plant(paths)
    settings = StreamSettings(interval_s=1, heartbeat_s=1, max_duration_s=3)
    app = DashboardApp.create(("demo",), stream=settings, clock=lambda: FIXED_NOW,
                              daemon=DaemonReader(caller=fake_daemon()))  # fmt: skip
    srv = make_server(app, "127.0.0.1", 0)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", paths
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(5)


def _assert_clean(text: str, where: str) -> None:
    for probe in PROBE_LIST:
        assert PROBES[probe] not in text, (where, probe)


@pytest.mark.parametrize("path", ["logs?limit=200", "audit?limit=200&kind=tx_fee_waiver",
                                  "strategy-errors"])  # fmt: skip
def test_probes_never_leave_through_reads(served: tuple[str, ProfilePaths], path: str) -> None:
    url, _paths = served
    response = httpx.get(f"{url}/api/v1/profiles/demo/{path}", headers=AUTH)

    assert response.status_code == 200
    assert len(response.json()["data"]) >= len(PROBE_LIST)
    _assert_clean(response.text, path)


def test_probes_never_leave_through_the_stream_tail(served: tuple[str, ProfilePaths]) -> None:
    url, paths = served

    def append() -> None:
        time.sleep(0.5)
        with (paths.logs / "taos.log").open("a", encoding="utf-8") as handle:
            handle.write(_log_lines())

    writer = threading.Thread(target=append)
    writer.start()
    with httpx.stream("GET", f"{url}/api/v1/stream?logs=demo", headers=AUTH,
                      timeout=10) as response:  # fmt: skip
        raw = "".join(response.iter_text())
    writer.join()

    batches = [json.loads(b.split("data: ", 1)[1]) for b in raw.split("\n\n")
               if "event: log" in b]  # fmt: skip
    assert sum(len(b["lines"]) for b in batches) == len(PROBE_LIST)
    _assert_clean(raw, "stream")
