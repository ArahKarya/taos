"""Teks bebas API v1 disensor (B58 review): rahasia yang tertanam di journal/state tidak keluar."""

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta

import httpx
import pytest

from taos.config.profile import ProfilePaths
from taos.journal import db
from taos.obs.logging import redact
from tests.integration.dashboard.api_seed import seed_api
from tests.integration.dashboard.seed import FIXED_NOW, TOKEN, make_profile
from tests.integration.dashboard.test_server import serving

URLSAFE = "Zx9_Kq-2mN8_pR4-tV6_wY1-aB3_cD5-eF7g"  # bentuk secrets.token_urlsafe
BOT = "https://api.telegram.org/bot123456789:AAH-x_Y9zQw8vU7tS6rR5qP4oO3nN2mM1lK/sendMessage"
CREDS = "https://user:hunter2@example.com/feed"
QUERY = "https://example.com/hook?token=s3cr3tvalue&x=1"
PATH = "/var/lib/taos/profiles/demo/trades.db"
PLANTED = f"failed {URLSAFE} {BOT} {CREDS} {QUERY} at {PATH}"
SECRETS = (
    URLSAFE,
    "AAH-x_Y9zQw8vU7tS6rR5qP4oO3nN2mM1lK",
    "hunter2",
    "s3cr3tvalue",
    "/var/lib/taos",
)
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.mark.parametrize("secret", [URLSAFE, BOT, CREDS, QUERY])
def test_redact_patterns(secret: str) -> None:
    out = redact(f"x {secret} y")

    assert "***" in out
    for leaked in SECRETS[:4]:
        assert leaked not in out


def _plant(paths: ProfilePaths) -> None:
    conn = db.open_database(paths.trades_db, "trades")
    at = (FIXED_NOW - timedelta(minutes=1)).isoformat()
    try:
        with db.transaction(conn):
            sid = conn.execute("SELECT id FROM strategies LIMIT 1").fetchone()[0]
            signal, intent = uuid.uuid4().hex, uuid.uuid4().hex
            conn.execute(
                "INSERT INTO signals (id, strategy_id, symbol, venue, direction, rationale, source,"
                " session_id, message_id, idempotency_key, created_at)"
                " VALUES (?, ?, 'BTC/USDT', 'paper', 'long', ?, 'scan', 's', 'm', ?, ?)",
                (signal, sid, PLANTED, uuid.uuid4().hex, at),
            )
            conn.execute(
                "INSERT INTO order_intents (id, signal_id, venue, symbol, side, type, qty, origin,"
                " rationale, session_id, message_id, created_at) VALUES (?, ?, 'paper',"
                " 'BTC/USDT', 'buy', 'market', '0.01', 'agent', ?, 's', 'm', ?)",
                (intent, signal, PLANTED, at),
            )
            details = [{"check": "R5", "passed": False, "detail": PLANTED}]
            conn.execute(
                "INSERT INTO risk_decisions VALUES"
                " (?, ?, 'rejected', 'R5', 'transient', ?, 'h', ?)",
                (uuid.uuid4().hex, intent, json.dumps(details), at),
            )
    finally:
        conn.close()
    state = db.open_database(paths.state_db, "state")
    try:
        with db.transaction(state):
            state.execute(
                "INSERT INTO scheduler_runs (job, slot, status, attempts, detail, started_at)"
                " VALUES ('scan:momentum', ?, 'error', 1, ?, ?)",
                ((FIXED_NOW + timedelta(minutes=1)).isoformat(), PLANTED, FIXED_NOW.isoformat()),
            )
    finally:
        state.close()


@pytest.fixture
def url() -> Iterator[str]:
    paths = make_profile("demo")
    seed_api(paths)
    _plant(paths)
    with serving(("demo",)) as base:
        yield base


@pytest.mark.parametrize("endpoint", ["signals", "decisions", "jobs", "pipeline", "overview"])
def test_planted_secrets_never_leave_the_api(url: str, endpoint: str) -> None:
    body = httpx.get(f"{url}/api/v1/profiles/demo/{endpoint}", headers=AUTH).text

    for leaked in SECRETS:
        assert leaked not in body, (endpoint, leaked)


def test_redacted_text_still_shows_shape(url: str) -> None:
    signal = httpx.get(f"{url}/api/v1/profiles/demo/signals", headers=AUTH).json()["data"][0]

    assert signal["rationale"].startswith("failed ***")
    assert "trades.db" in signal["rationale"]  # path diringkas ke nama berkas


def test_query_token_is_ignored_in_tailnet_mode() -> None:
    make_profile("demo", token=None)
    with serving(("demo",), auth_mode="tailnet", trust_loopback=True) as base:
        response = httpx.get(f"{base}/?token={TOKEN}", follow_redirects=False)

    assert response.status_code == 200
    assert "set-cookie" not in response.headers
