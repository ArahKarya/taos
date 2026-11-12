"""U4b: jawaban handler sungguhan berbentuk sama dengan `tests/fixtures/ui_api/u4/strategy/*.json`
(kunci dan tipe JSON; `null` cocok dengan tipe apa pun; `result`, `params`, `fields` berkunci
dinamis). Frontend membangun mock dari fixture ini."""

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx

from tests.integration.dashboard.actions_env import PROFILE, STRATEGY, Rig, key, rig
from tests.integration.dashboard.test_api import _floats, _shape

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "ui_api" / "u4" / "strategy"
DYNAMIC = {"result", "params", "fields"}


def _strip(value: Any) -> Any:
    if isinstance(value, dict):
        items: dict[str, Any] = value
        return {k: ({} if k in DYNAMIC else _strip(v)) for k, v in items.items()}
    if isinstance(value, list):
        return [_strip(v) for v in value]  # pyright: ignore[reportUnknownVariableType]
    return value


def _check(name: str, response: httpx.Response) -> None:
    fixture = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    body = response.json()
    assert _shape(_strip(fixture), _strip(body)) == [], (name, body)
    assert _floats(body) == [], name


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _validate(r: Rig, body: dict[str, object]) -> httpx.Response:
    return httpx.post(f"{r.url}/api/v1/profiles/{PROFILE}/strategies/validate", json=body,
                      headers={"Origin": r.url, "X-TAOS-Action": "1"})  # fmt: skip


def test_every_u4_strategy_fixture_matches_the_real_handlers() -> None:
    with rig() as r:
        live = (r.paths.skills / "ema-trend" / "SKILL.md").read_bytes()
        edited = STRATEGY.replace("fast: 20", "fast: 10")
        body = {"strategy": "ema-trend", "content": edited, "base_sha256": _sha(live)}
        staged = r.post("strategy-save", {"idempotency_key": key(1), **body})
        _check("action_strategy_save_staged", staged)
        vid = staged.json()["data"]["result"]["version_id"]
        _check("source", r.get("strategies/ema-trend/source"))
        _check("version", r.get(f"strategies/ema-trend/versions/{vid}"))
        _check("diff", r.get("strategies/ema-trend/diff", to=str(vid)))
        _check("templates", r.get("strategy-templates"))
        _check("validate_ok", _validate(r, {"content": STRATEGY, "name": "ema-trend"}))
        loose = STRATEGY.replace(
            "timeframe: 4h", "timeframe: 4h\nrisk_overrides: {max_order_pct: 50}"
        )
        _check("validate_errors", _validate(r, {"content": loose}))
        _check("error_base_changed", r.post("strategy-save", {
            "idempotency_key": key(2), "strategy": "ema-trend", "content": edited,
            "base_sha256": "a" * 64}))  # fmt: skip
        bad = r.post("strategy-save", {"idempotency_key": key(3), "strategy": "ema-trend",
                                       "content": loose, "base_sha256": _sha(live)})  # fmt: skip
        bad_vid = bad.json()["data"]["result"]["version_id"]
        bad_sha = bad.json()["data"]["result"]["sha256"]
        _check("error_overrides_loosen", r.post("strategy-activate", {
            "idempotency_key": key(4), "strategy": "ema-trend", "sha256": bad_sha,
            "version_id": bad_vid, "confirm": PROFILE}))  # fmt: skip
        _check("audit_strategy_version", r.get("audit", kind="strategy_version"))
        _check("versions", r.get("strategies/ema-trend/versions"))
        _check("action_strategy_activate", r.post("strategy-activate", {
            "idempotency_key": key(5), "strategy": "ema-trend",
            "sha256": staged.json()["data"]["result"]["sha256"], "version_id": vid,
            "confirm": PROFILE}))  # fmt: skip
        _check(
            "action_strategy_archive",
            r.post(
                "strategy-archive",
                {"idempotency_key": key(6), "strategy": "ema-trend", "confirm": PROFILE},
            ),
        )
        _check("action_strategy_restore", r.post("strategy-restore", {
            "idempotency_key": key(7), "strategy": "ema-trend", "to": "draft",
            "confirm": PROFILE}))  # fmt: skip
        draft = (r.paths.skills / "ema-trend" / "SKILL.md").read_bytes()
        _check("action_strategy_save", r.post("strategy-save", {
            "idempotency_key": key(8), "strategy": "ema-trend",
            "content": draft.decode().replace("fast: 10", "fast: 12"),
            "base_sha256": _sha(draft)}))  # fmt: skip
        _check(
            "action_strategy_create",
            r.post(
                "strategy-create",
                {"idempotency_key": key(9), "strategy": "my-trend", "template": "ema-trend-4h"},
            ),
        )
