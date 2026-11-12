"""U4a (B61): jawaban handler sungguhan berbentuk sama dengan `tests/fixtures/ui_api/u4/settings`,
dan nilai rahasia tidak pernah keluar lewat HTTP (dashboard -> rpc-ui.sock -> daemon)."""

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import httpx
import pytest

from taos.settings.files import file_hash
from tests.integration.dashboard.actions_env import CONFIG, PROFILE, Rig, key, rig
from tests.integration.dashboard.test_api import _floats, _shape

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "u4" / "settings"
DYNAMIC = {"result", "fields", "value", "old", "new", "default", "min", "max", "choices"}
LIVE = CONFIG.replace(
    "equity_allocation: 1000\n",
    "mode: live_micro\nequity_allocation: 1000\n"
    "venues:\n  paper: {type: paper}\n"
    "  binance: {type: ccxt, exchange: binance, testnet: true}\n",
).replace("paper: [BTC/USDT]", "paper: [BTC/USDT]\n    binance: [BTC/USDT, ETH/USDT]")
KEY = "PLANTEDweb" + "M4" * 27
CONFIRM = {"confirm": PROFILE}


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        items: dict[str, Any] = value
        return {k: ({} if k in DYNAMIC else _strip(v)) for k, v in items.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def _check(name: str, response: httpx.Response) -> dict[str, Any]:
    fixture = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body: dict[str, Any] = response.json()
    assert _shape(_strip(fixture), _strip(body)) == [], (name, body)
    assert _floats(body) == [], name
    return body


def _apply(r: Rig, n: int, *changes: tuple[str, object], base: str | None = None) -> httpx.Response:
    body = {
        "idempotency_key": key(n),
        **CONFIRM,
        "base_hash": base or file_hash(r.paths.config.read_bytes()),
        "changes": [{"path": p, "value": v} for p, v in changes],
    }
    return r.post("settings-apply", body)


def _env(r: Rig) -> None:
    keys = f"BINANCE_API_KEY={'a' * 64}\nBINANCE_API_SECRET={'b' * 64}\n"
    r.paths.env.write_text(keys)
    r.paths.env.chmod(0o600)


def test_every_u4_settings_fixture_matches_the_real_handlers() -> None:
    with rig(LIVE) as r:
        _env(r)
        settings = _check("settings", r.get("settings"))["data"]
        assert settings["running"]["daemon"] == "up"
        assert settings["delay_applies"] is True
        assert settings["delay_reason"] == "file_mode_live"
        assert settings["running"]["mode"] == "live_micro"
        assert settings["file"]["file_hash"] == file_hash(r.paths.config.read_bytes())
        _check("secrets", r.get("secrets"))
        _check("action_settings_apply", _apply(r, 1, ("risk.max_order_pct", "1.5")))
        staged = _check(
            "action_settings_staged",
            _apply(r, 2, ("risk.allowlist.binance", ["BTC/USDT", "SOL/USDT"])),
        )
        assert staged["data"]["result_code"] == "applied_and_staged"
        assert r.get("settings").json()["data"]["staged"][0]["path"] == "risk.allowlist.binance"
        staged_id = staged["data"]["result"]["staged"][0]
        _check(
            "action_settings_cancel",
            r.post("settings-cancel", {"idempotency_key": key(3), "staged_id": staged_id}),
        )
        _check(
            "action_secret_set",
            r.post(
                "secret-set",
                {"idempotency_key": key(4), **CONFIRM, "name": "BRAVE_API_KEY", "value": "b" * 30},
            ),
        )
        _check(
            "action_secret_unset",
            r.post("secret-unset", {"idempotency_key": key(5), **CONFIRM, "name": "BRAVE_API_KEY"}),
        )
        _check("error_stale_base", _apply(r, 6, ("risk.max_order_pct", "1"), base="0" * 64))
        assert _apply(r, 7, ("risk.max_order_pct", "1"), base="0" * 64).status_code == 409
        _check("error_config_invalid", _apply(r, 8, ("risk.daily_loss_pct", "0.5")))
        _check(
            "error_not_supervised", r.post("daemon-restart", {"idempotency_key": key(9), **CONFIRM})
        )
        bad = r.post(
            "secret-set",
            {"idempotency_key": key(10), **CONFIRM, "name": "BINANCE_API_KEY", "value": "short"},
        )
        assert bad.status_code == 400
        _check("error_bad_secret", bad)
        _check("audit_settings_change", r.get("audit", kind="settings_change"))


def test_actions_list_offers_the_u4_actions_with_confirmation() -> None:
    with rig() as r:
        actions = {a["name"]: a for a in r.get("actions").json()["data"]["actions"]}
        for name in ("settings-apply", "secret-set", "secret-unset", "daemon-restart"):
            assert actions[name]["confirm"] is True
        assert actions["secret-set"]["rate_limit"] == {"limit": 5, "window_s": 3600}


def test_secret_value_never_leaves_the_daemon_over_http(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    with rig() as r:
        _env(r)
        seen = [
            r.post(
                "secret-set",
                {"idempotency_key": key(1), **CONFIRM, "name": "BINANCE_API_KEY", "value": KEY},
            )
        ]
        seen.append(
            r.post(
                "secret-set",
                {"idempotency_key": key(1), **CONFIRM, "name": "BINANCE_API_KEY", "value": KEY},
            )
        )  # replay
        seen.append(
            r.post(
                "secret-set",
                {
                    "idempotency_key": key(2),
                    **CONFIRM,
                    "name": "BINANCE_API_KEY",
                    "value": KEY + "=",
                },
            )
        )
        seen += [
            r.get("secrets"),
            r.get("settings"),
            r.get("audit"),
            r.get("audit", kind="web_action"),
            r.get("audit", kind="settings_change"),
        ]
        assert seen[0].json()["data"]["result_code"] == "secret_set"
        assert seen[1].json()["data"]["replayed"] is True
        assert seen[2].status_code == 400
        status = {i["name"]: i["set"] for i in seen[3].json()["data"]["items"]}
        assert status["BINANCE_API_KEY"] is True
        digest = hashlib.sha256(KEY.encode()).hexdigest()
        db = b"".join(p.read_bytes() for p in r.paths.root.glob("state.db*"))
        logs = b"".join(p.read_bytes() for p in (r.paths.root / "logs").rglob("*") if p.is_file())
        for blob in [*(s.content for s in seen), db, logs, caplog.text.encode()]:
            assert KEY.encode() not in blob
            assert b"PLANTED" not in blob
            assert digest.encode() not in blob
