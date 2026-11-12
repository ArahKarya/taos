"""U4b (B62): editor strategi web lewat rig daemon + dashboard sungguhan.

Inti yang dibuktikan: strategi aktif tidak pernah berubah tanpa aktivasi ulang, override yang
melonggarkan ditolak, konkurensi optimistis, tulis atomik + riwayat, pin strategi buatan agent,
symlink/ukuran ditolak.
"""

import hashlib
import os
from collections.abc import Iterator
from contextlib import closing
from typing import Any

import httpx
import pytest

from taos.journal import db
from taos.skills.activation import reviewed
from taos.skills.loader import parse_strategy
from tests.integration.dashboard.actions_env import PROFILE, STRATEGY, Rig, key, rig

NAME = "ema-trend"


@pytest.fixture
def r() -> Iterator[Rig]:
    with rig() as built:
        yield built


def _data(response: httpx.Response) -> Any:
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _refused(response: httpx.Response) -> str:
    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "refused"
    return str(error["result_code"])


def _file(r: Rig, name: str = NAME) -> bytes:
    return (r.paths.skills / name / "SKILL.md").read_bytes()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _save(
    r: Rig, n: int, content: str, *, base: str | None = None, name: str = NAME
) -> httpx.Response:
    body = {"idempotency_key": key(n), "strategy": name, "content": content,
            "base_sha256": base or _sha(_file(r, name))}  # fmt: skip
    return r.post("strategy-save", body)


def _activate(
    r: Rig, n: int, sha: str, version: int | None = None, name: str = NAME
) -> httpx.Response:
    body: dict[str, Any] = {"idempotency_key": key(n), "strategy": name, "sha256": sha,
                            "confirm": PROFILE}  # fmt: skip
    if version is not None:
        body["version_id"] = version
    return r.post("strategy-activate", body)


EDITED = STRATEGY.replace("fast: 20", "fast: 10")


# --- strategi aktif tidak pernah berubah diam-diam ----------------------------------------


def test_saving_an_active_strategy_only_stages_a_version(r: Rig) -> None:
    before = _file(r)
    staged = _data(_save(r, 1, EDITED))

    assert staged["result_code"] == "staged"
    assert staged["result"]["mode"] == "staged"
    assert _file(r) == before  # berkas yang berjalan tidak tersentuh
    source = _data(r.get(f"strategies/{NAME}/source"))
    assert source["edit_mode"] == "staged"
    assert source["staged"]["version_id"] == staged["result"]["version_id"]
    assert source["sha256"] == _sha(before)


def test_staged_content_reaches_the_file_only_through_activation(r: Rig) -> None:
    staged = _data(_save(r, 1, EDITED))["result"]
    vid, sha = staged["version_id"], staged["sha256"]

    wrong = _activate(r, 2, "0" * 64, vid)
    unconfirmed = r.post("strategy-activate", {"idempotency_key": key(3), "strategy": NAME,
                                               "sha256": sha, "version_id": vid})  # fmt: skip
    assert _refused(wrong) == "sha_mismatch"
    assert unconfirmed.status_code == 400
    assert unconfirmed.json()["error"]["code"] == "confirm_mismatch"
    assert b"fast: 20" in _file(r)

    done = _data(_activate(r, 4, sha, vid))
    assert done["result_code"] == "activated"
    assert done["result"]["restart_required"] is True
    assert b"fast: 10" in _file(r)
    strategy = parse_strategy(_file(r).decode(), r.paths.skills / NAME / "SKILL.md")
    assert strategy.spec.status == "active"
    assert reviewed(r.paths.state_db, strategy)  # pin = sha berkas yang ditulis
    assert done["result"]["sha256"] == _sha(_file(r))


def test_save_cannot_change_status_or_creator(r: Rig) -> None:
    to_draft = _save(r, 1, STRATEGY.replace("status: active", "status: draft"))
    to_agent = _save(r, 2, STRATEGY.replace("created_by: operator", "created_by: agent"))

    assert _refused(to_draft) == "status_changed"
    assert _refused(to_agent) == "created_by_changed"


def test_unpause_is_refused_after_an_edit(r: Rig) -> None:
    r.post("strategy-pause", {"idempotency_key": key(1), "strategy": NAME})
    watch = _file(r).decode()
    _data(_save(r, 2, watch.replace("fast: 20", "fast: 10")))
    body = {"idempotency_key": key(3), "strategy": NAME, "confirm": PROFILE}

    assert _refused(r.post("strategy-unpause", body)) == "not_paused"
    assert b"status: watch" in _file(r)


# --- override hanya boleh memperketat -----------------------------------------------------


def test_activation_refuses_overrides_that_loosen_the_profile(r: Rig) -> None:
    loose = EDITED.replace(
        'schedule: "5 */4 * * *"', 'schedule: "5 */4 * * *"\nrisk_overrides: {max_order_pct: 50}'
    )
    staged = _data(_save(r, 1, loose))["result"]
    before = _file(r)

    refused = _activate(r, 2, staged["sha256"], staged["version_id"])
    assert _refused(refused) == "overrides_loosen"
    assert "loosen" in refused.json()["error"]["message"]
    assert _file(r) == before

    tight = EDITED.replace(
        'schedule: "5 */4 * * *"', 'schedule: "5 */4 * * *"\nrisk_overrides: {max_order_pct: 1}'
    )
    ok = _data(_save(r, 3, tight))["result"]
    assert _data(_activate(r, 4, ok["sha256"], ok["version_id"]))["result_code"] == "activated"


def test_validate_reports_errors_with_line_numbers(r: Rig) -> None:
    loose = STRATEGY.replace(
        'schedule: "5 */4 * * *"', 'schedule: "5 */4 * * *"\nrisk_overrides: {max_order_pct: 50}'
    )
    bad_ema = STRATEGY.replace("fast: 20, slow: 50", "fast: 60, slow: 50")
    url = f"{r.url}/api/v1/profiles/{PROFILE}/strategies/validate"
    headers = {"Origin": r.url, "X-TAOS-Action": "1"}

    loosened = httpx.post(url, json={"content": loose, "name": NAME}, headers=headers).json()
    schema = httpx.post(url, json={"content": bad_ema}, headers=headers).json()
    no_header = httpx.post(url, json={"content": loose}, headers={"Origin": r.url})

    errors = loosened["data"]["errors"]
    assert loosened["data"]["valid"] is False
    assert errors[0]["code"] == "risk_overrides"
    assert errors[0]["line"] == 15
    assert loosened["data"]["save"] == {"mode": "staged", "reason": None}
    assert schema["data"]["errors"][0]["code"] == "schema"
    assert schema["data"]["errors"][0]["line"] == 9
    assert no_header.status_code == 403
    assert _file(r) == STRATEGY.encode()


# --- konkurensi optimistis, tulis atomik, riwayat -----------------------------------------


def test_base_sha_mismatch_is_409_and_nothing_changes(r: Rig) -> None:
    draft = "ema-trend-4h"
    text = _file(r, draft).decode()
    stale = _save(r, 1, text.replace("fast: 20", "fast: 10"), base="a" * 64, name=draft)

    assert _refused(stale) == "base_changed"
    assert _file(r, draft).decode() == text


def test_draft_save_writes_atomically_and_keeps_history(r: Rig) -> None:
    draft = "ema-trend-4h"
    original = _file(r, draft).decode()
    edited = original.replace("fast: 20", "fast: 12")
    saved = _data(_save(r, 1, edited, name=draft))["result"]

    assert saved["mode"] == "file"
    assert _file(r, draft).decode() == edited
    assert oct(os.stat(r.paths.skills / draft / "SKILL.md").st_mode & 0o777) == "0o600"
    assert not [p for p in (r.paths.skills / draft).iterdir() if p.name.endswith(".tmp")]
    versions = _data(r.get(f"strategies/{draft}/versions"))
    assert [v["kind"] for v in versions] == ["saved", "baseline"]
    assert versions[0]["live"] is True
    old = versions[1]["id"]
    assert _data(r.get(f"strategies/{draft}/versions/{old}"))["content"] == original
    diff = _data(r.get(f"strategies/{draft}/diff", to=str(old)))
    assert diff["added"] == 1
    assert diff["removed"] == 1
    assert "+  - { type: ema_cross, fast: 20, slow: 50 }" in diff["diff"]
    restored = _data(_save(r, 2, original, name=draft))["result"]  # pulihkan = simpan isi lama
    assert restored["sha256"] == _sha(original.encode())


def test_history_is_bounded(r: Rig) -> None:
    from taos.webactions.strategy_versions import KEEP, Author, VersionStore  # noqa: PLC0415

    store = VersionStore(r.paths.state_db)
    for i in range(KEEP + 5):
        store.add("ema-trend-4h", f"v{i}", "staged", Author("x", None))
    with closing(db.open_database(r.paths.state_db, "state")) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM strategy_versions WHERE name = 'ema-trend-4h'"
        ).fetchone()[0]
    assert count == KEEP


# --- pin strategi buatan agent ------------------------------------------------------------


def _agent(r: Rig, status: str) -> str:
    name = "agent-dip"
    folder = r.paths.skills / name
    folder.mkdir()
    text = (
        STRATEGY.replace("name: ema-trend", f"name: {name}")
        .replace("created_by: operator", "created_by: agent")
        .replace("status: active", f"status: {status}")
    )
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    if status != "draft":
        from taos.skills.activation import record_review  # noqa: PLC0415

        record_review(r.paths.state_db, name, _sha(text.encode()))
    return name


def _loaded(r: Rig, name: str) -> Any:
    return parse_strategy(_file(r, name).decode(), r.paths.skills / name / "SKILL.md")


def test_agent_strategy_keeps_its_pin_on_a_staged_save(r: Rig) -> None:
    name = _agent(r, "active")
    text = _file(r, name).decode()
    _data(_save(r, 1, text.replace("fast: 20", "fast: 10"), name=name))

    assert reviewed(r.paths.state_db, _loaded(r, name))  # versi yang ditinjau tetap berjalan


def test_agent_draft_save_invalidates_the_review_until_reactivated(r: Rig) -> None:
    name = _agent(r, "active")
    archive = {"idempotency_key": key(1), "strategy": name, "confirm": PROFILE}
    _data(r.post("strategy-archive", archive))
    restore = {"idempotency_key": key(2), "strategy": name, "to": "draft", "confirm": PROFILE}
    _data(r.post("strategy-restore", restore))
    assert reviewed(r.paths.state_db, _loaded(r, name))  # hanya status: tinjauan tetap

    text = _file(r, name).decode()
    saved = _data(_save(r, 3, text.replace("fast: 20", "fast: 10"), name=name))["result"]
    assert saved["review_invalidated"] is True
    assert not reviewed(r.paths.state_db, _loaded(r, name))
    done = _data(_activate(r, 4, saved["sha256"], name=name))["result"]
    assert done["status_after"] == "active"
    assert reviewed(r.paths.state_db, _loaded(r, name))


# --- symlink, ukuran, arsip ---------------------------------------------------------------


def test_symlinks_are_refused(r: Rig) -> None:
    target = r.paths.skills / "ema-trend-4h" / "SKILL.md"
    folder = r.paths.skills / "linked"
    folder.mkdir()
    (folder / "SKILL.md").symlink_to(target)
    (r.paths.skills / "dirlink").symlink_to(r.paths.skills / "ema-trend-4h")
    text = target.read_text()
    base = _sha(target.read_bytes())

    assert _refused(_save(r, 1, text, base=base, name="linked")) == "symlink_refused"
    assert _refused(_save(r, 2, text, base=base, name="dirlink")) == "symlink_refused"
    assert r.get("strategies/linked/source").status_code == 404
    assert target.read_text() == text


def test_oversize_content_is_refused(r: Rig) -> None:
    big = _file(r, "ema-trend-4h").decode() + "x" * 21_000
    response = _save(r, 1, big, name="ema-trend-4h")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_large"


def test_archive_and_restore_never_straight_to_active(r: Rig) -> None:
    confirm = {"strategy": NAME, "confirm": PROFILE}
    _data(r.post("strategy-archive", {"idempotency_key": key(1), **confirm}))
    assert _refused(_save(r, 2, _file(r).decode())) == "archived"
    active = r.post("strategy-restore", {"idempotency_key": key(3), "to": "active", **confirm})
    assert active.status_code == 400
    assert _refused(_activate(r, 4, _sha(_file(r)))) == "archived"
    done = _data(r.post("strategy-restore", {"idempotency_key": key(5), "to": "watch", **confirm}))

    assert done["result"]["status_after"] == "watch"
    assert b"status: watch" in _file(r)
    again = r.post("strategy-restore", {"idempotency_key": key(6), "to": "draft", **confirm})
    assert _refused(again) == "not_archived"


def test_create_from_a_template(r: Rig) -> None:
    body = {"idempotency_key": key(1), "strategy": "my-trend", "template": "ema-trend-4h"}
    created = _data(r.post("strategy-create", body))["result"]
    again = r.post("strategy-create", {**body, "idempotency_key": key(2)})
    unknown = r.post("strategy-create", {**body, "idempotency_key": key(3), "strategy": "x2",
                                         "template": "nope"})  # fmt: skip

    spec = _loaded(r, "my-trend").spec
    assert (spec.status, spec.created_by, spec.pinned) == ("draft", "operator", False)
    assert created["sha256"] == _sha(_file(r, "my-trend"))
    assert _refused(again) == "exists"
    assert _refused(unknown) == "unknown_template"
    templates = _data(r.get("strategy-templates"))
    assert "ema-trend-4h" in [t["name"] for t in templates]


def test_backtest_runs_a_stored_version(r: Rig) -> None:
    staged = _data(_save(r, 1, EDITED))["result"]
    body = {"idempotency_key": key(2), "strategy": NAME, "mode": "run", "from": "2026-08-01",
            "to": "2026-09-01", "version_id": staged["version_id"]}  # fmt: skip
    started = _data(r.post("backtest", body))
    _wait_child(r)

    argv = r.spawner.argv[0]
    folder = argv[argv.index("--skills-dir") + 1]
    staged_file = os.path.join(folder, NAME, "SKILL.md")
    with open(staged_file, encoding="utf-8") as handle:
        assert handle.read() == EDITED
    r.spawner.children[0].release.set()
    assert started["status"] == "accepted"
    assert b"fast: 20" in _file(r)  # berkas profil tidak tersentuh


def _wait_child(r: Rig) -> None:
    import time  # noqa: PLC0415

    deadline = time.monotonic() + 10
    while not r.spawner.children and time.monotonic() < deadline:
        time.sleep(0.02)


def test_u4_writes_appear_in_the_audit_feed(r: Rig) -> None:
    _data(_save(r, 1, EDITED))
    items = _data(r.get("audit", kind="strategy_version"))

    assert items[0]["summary_code"] == "strategy_staged"
    assert items[0]["actor"].startswith("web:")
    web = _data(r.get("audit", kind="web_action"))
    assert web[0]["fields"]["action"] == "strategy-save"
