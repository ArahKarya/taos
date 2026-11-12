"""Cek control room lewat HTTPS dari alamat "tailnet" sungguhan (netns tailnet-client)."""

import json
import time
from datetime import UTC, datetime, timedelta

from rh_common import (
    HOME,
    OPERATOR,
    OUTSIDER,
    PI_IP,
    PROFILES,
    PY,
    STRATEGY,
    TAGGED,
    VIEWER,
    action,
    brief,
    data,
    error_code,
    guarded,
    http,
    new_key,
    sh,
)

API = "/api/v1/profiles"
ALL_ACTIONS = (
    "kill",
    "panic",
    "resume",
    "strategy-pause",
    "strategy-unpause",
    "pipeline-run",
    "backtest",
    "backtest-cancel",
    "memory-accept",
    "memory-reject",
    "chat",
    "chat-new",
    # U4a/U4b/U5: non-operator juga ditolak untuk setelan, kunci, restart, strategi, promosi.
    "settings-apply",
    "settings-cancel",
    "secret-set",
    "secret-unset",
    "daemon-restart",
    "strategy-save",
    "strategy-create",
    "strategy-activate",
    "strategy-archive",
    "strategy-restore",
    "promote",
    "promote-commit",
    "promote-cancel",
    "demote",
)


def _ok(reply: dict[str, object], status: str, code: str) -> bool:
    found = data(reply)
    return (
        reply.get("status") == 200
        and found.get("status") == status
        and (found.get("result_code") == code)
    )


def _app() -> tuple[bool, str]:
    reply = http(OPERATOR, "GET", "/app/")
    text = str(reply.get("text", ""))
    return reply.get("status") == 200 and "<html" in text.lower(), brief(reply)[:120]


def _session() -> tuple[bool, str]:
    found = data(http(OPERATOR, "GET", "/api/v1/session"))
    identity = found.get("identity") or {}
    ok = found.get("auth") == "tailnet" and found.get("can_act") is True
    ok = ok and isinstance(identity, dict) and identity.get("login") == "test@example.com"
    return ok, json.dumps(
        {k: found.get(k) for k in ("auth", "can_act", "act_reason", "identity", "tls", "profiles")}
    )[:300]


def _audit_has(profile: str, action_id: str, src: str = OPERATOR) -> bool:
    body = http(src, "GET", f"{API}/{profile}/audit?kind=web_action&limit=200").get("json")
    items = body.get("data", []) if isinstance(body, dict) else []
    return any(isinstance(i, dict) and (i.get("ref") or {}).get("id") == action_id for i in items)


def _kill_resume(profile: str) -> tuple[bool, str]:
    key = new_key()
    kill = action(OPERATOR, profile, "kill", {"confirm": profile}, key=key)
    replay = action(OPERATOR, profile, "kill", {"confirm": profile}, key=key)
    kill_id = str(data(kill).get("action_id"))
    audited = _audit_has(profile, kill_id)
    status = sh(
        [PY, "-m", "taos", "status", "--profile", profile],
        user="taos",
        env={"TAOS_HOME": str(HOME)},
    )
    resume = action(OPERATOR, profile, "resume", {"confirm": profile, "reason": "rehearsal"})
    ok = _ok(kill, "done", "kill_on") and data(replay).get("replayed") is True
    ok = ok and data(replay).get("action_id") == kill_id and audited
    ok = ok and _ok(resume, "done", "resumed")
    return ok, (
        f"kill {brief(kill)[:110]} | replayed={data(replay).get('replayed')}"
        f" | in audit={audited} | resume {data(resume).get('result_code')}"
        f" | cli status kill line: {_kill_line(status.stdout)}"
    )


def _kill_line(text: str) -> str:
    return next((ln.strip() for ln in text.splitlines() if "kill" in ln.lower()), "-")[:80]


def _guards(profile: str) -> tuple[bool, str]:
    no_header = action(OPERATOR, profile, "kill", {"confirm": profile}, header=False)
    bad_origin = action(
        OPERATOR, profile, "kill", {"confirm": profile}, origin="https://evil.example"
    )
    wrong_confirm = action(OPERATOR, profile, "kill", {"confirm": "nope"})
    no_reason = action(OPERATOR, profile, "resume", {"confirm": profile})
    sweep = action(
        OPERATOR,
        profile,
        "backtest",
        {"strategy": STRATEGY[profile], "mode": "sweep", "from": "2026-01-01", "to": "2026-02-01"},
    )
    codes = [error_code(r) for r in (no_header, bad_origin, wrong_confirm, no_reason, sweep)]
    want = [
        "missing_action_header",
        "forbidden",
        "confirm_mismatch",
        "reason_required",
        "mode_not_allowed",
    ]
    return codes == want, f"codes {codes}"


def _strategy(profile: str) -> tuple[bool, str]:
    name = STRATEGY[profile]
    skill = HOME / "profiles" / profile / "skills" / name / "SKILL.md"
    pause = action(OPERATOR, profile, "strategy-pause", {"strategy": name})
    paused_text = "status: watch" in skill.read_text()
    mode_paused = oct(skill.stat().st_mode & 0o777)
    again = action(OPERATOR, profile, "strategy-unpause", {"strategy": name, "confirm": profile})
    active_text = "status: active" in skill.read_text()
    twice = action(OPERATOR, profile, "strategy-unpause", {"strategy": name, "confirm": profile})
    ok = _ok(pause, "done", "paused") and paused_text and _ok(again, "done", "unpaused")
    ok = ok and active_text and mode_paused == "0o640" and error_code(twice) == "refused"
    return ok, (
        f"pause {data(pause).get('result_code')} (file watch={paused_text},"
        f" mode {mode_paused}); unpause {data(again).get('result_code')}"
        f" (file active={active_text}); unpause again -> {brief(twice)[:90]}"
    )


def _pipeline(profile: str) -> tuple[bool, str]:
    reply = action(OPERATOR, profile, "pipeline-run", {"pipeline": "scan-brief"})
    run_id = str((data(reply).get("result") or {}).get("run_id"))  # type: ignore[union-attr]
    run = http(OPERATOR, "GET", f"{API}/{profile}/pipeline/runs/{run_id}")
    found = data(run)
    ok = _ok(reply, "accepted", "queued") and run.get("status") == 200
    return (
        ok,
        f"run {run_id}: {json.dumps({k: found.get(k) for k in ('status', 'counts')})}",
    )


def _backtest(profile: str) -> tuple[bool, str]:
    today = datetime.now(UTC).date()
    body = {
        "strategy": STRATEGY[profile],
        "mode": "run",
        "from": (today - timedelta(days=75)).isoformat(),
        "to": (today - timedelta(days=1)).isoformat(),
    }
    reply = action(OPERATOR, profile, "backtest", body)
    job = str((data(reply).get("result") or {}).get("job_id"))  # type: ignore[union-attr]
    second = action(OPERATOR, profile, "backtest", body)
    found: dict[str, object] = {}
    started = time.monotonic()
    while time.monotonic() - started < 300:
        found = data(http(OPERATOR, "GET", f"{API}/{profile}/backtests/{job}"))
        if found.get("status") not in {"queued", "running", None}:
            break
        time.sleep(3)
    result = found.get("result")
    ok = _ok(reply, "accepted", "queued") and found.get("status") == "done"
    ok = ok and isinstance(result, dict) and error_code(second) == "refused"
    return ok, (
        f"job {job} -> {found.get('status')} in {found.get('elapsed_s')} s,"
        f" summary {found.get('summary')}, error {str(found.get('error'))[:160]};"
        f" second job while running -> {brief(second)[:100]}"
    )


def _seed_proposal(profile: str, text: str) -> int:
    code = (
        "import sys\nfrom taos.config.profile import profile_paths\nfrom taos.journal import db\n"
        "from taos.memory.store import MemoryStore\n"
        "c = db.open_database(profile_paths(sys.argv[1]).state_db, 'state')\n"
        "print(MemoryStore(c).propose_profile(sys.argv[2]))\n"
    )
    done = sh([PY, "-c", code, profile, text], user="taos", env={"TAOS_HOME": str(HOME)})
    if done.returncode != 0:
        raise RuntimeError(f"seed failed: {done.stderr.strip()[-200:]}")
    return int(done.stdout.strip())


def _memory(profile: str) -> tuple[bool, str]:
    first = _seed_proposal(profile, f"Operator prefers short answers ({new_key()})")
    second = _seed_proposal(profile, f"Operator trades only BTC ({new_key()})")
    listed = http(OPERATOR, "GET", f"{API}/{profile}/agent/memory/proposals").get("json")
    items = listed.get("data", []) if isinstance(listed, dict) else []
    check = next((i["check"] for i in items if i.get("id") == first), None)
    bad = action(OPERATOR, profile, "memory-accept", {"proposal_id": first, "check": "000000"})
    accept = action(OPERATOR, profile, "memory-accept", {"proposal_id": first, "check": check})
    reject = action(OPERATOR, profile, "memory-reject", {"proposal_id": second})
    ok = check is not None and _ok(accept, "done", "accepted") and _ok(reject, "done", "rejected")
    ok = ok and error_code(bad) == "refused"
    return ok, (
        f"seeded {first},{second}; wrong check -> {brief(bad)[:80]};"
        f" accept {data(accept).get('result_code')}; reject {data(reject).get('result_code')}"
    )


def _chat(profile: str) -> tuple[bool, str]:
    reply = action(OPERATOR, profile, "chat", {"text": "status?"})
    body = reply.get("json") or {}
    err = body.get("error", {}) if isinstance(body, dict) else {}
    alive = sh(["systemctl", "is-active", f"taos-run@{profile}"]).stdout.strip()
    ok = reply.get("status") == 409 and err.get("result_code") == "chat_unavailable"
    return ok and alive == "active", f"{brief(reply)[:200]}; daemon {alive}"


def _viewer(profile: str, src: str, reason: str) -> tuple[bool, str]:
    session = data(http(src, "GET", "/api/v1/session"))
    reads = [
        http(src, "GET", f"{API}/{profile}/{r}").get("status")
        for r in ("overview", "audit", "strategies", "backtests")
    ]
    codes = {}
    for name in ALL_ACTIONS:
        reply = action(src, profile, name, {})
        codes[name] = f"{reply.get('status')}:{error_code(reply)}"
    refused = all(v == f"403:{reason}" for v in codes.values())
    ok = session.get("can_act") is False and session.get("act_reason") == reason
    ok = ok and all(s == 200 for s in reads) and refused
    detail = f"act_reason {session.get('act_reason')}; reads {reads}; actions "
    return ok, detail + ("all 403 " + reason if refused else json.dumps(codes))


def _viewer_audited(profile: str) -> tuple[bool, str]:
    body = http(OPERATOR, "GET", f"{API}/{profile}/audit?kind=web_action&limit=200").get("json")
    items = body.get("data", []) if isinstance(body, dict) else []
    mine = [i for i in items if (i.get("fields") or {}).get("login") == "viewer@example.com"]
    codes = {(i.get("fields") or {}).get("result_code") for i in mine}
    return bool(mine) and codes <= {"not_operator"}, f"{len(mine)} refusal rows, codes {codes}"


def _silent(src: str, netns: bool, what: str) -> tuple[bool, str]:
    reply = http(src, "GET", "/api/v1/session", netns=netns, timeout=8)
    return reply.get("status") is None and bool(reply.get("error")), f"{what}: {brief(reply)}"


def run() -> None:
    guarded("http: /app/ loads (operator)", _app)
    guarded("http: session tailnet, identity test@example.com, can_act", _session)
    for index, profile in enumerate(PROFILES):
        if index:
            # Batas laju kelas `emergency` (6/60 s) per LOGIN, lintas profil: tunggu jendela habis.
            print("(waiting 61 s for the per-login emergency rate-limit window)", flush=True)
            time.sleep(61)
        guarded(
            f"http: request guards (header/Origin/confirm/reason/sweep) ({profile})",
            lambda p=profile: _guards(p),
        )
        guarded(
            f"http: kill -> audit -> replay -> resume ({profile})",
            lambda p=profile: _kill_resume(p),
        )
        guarded(f"http: strategy pause/unpause ({profile})", lambda p=profile: _strategy(p))
        guarded(f"http: pipeline-run enqueued ({profile})", lambda p=profile: _pipeline(p))
        guarded(f"http: backtest child job completes ({profile})", lambda p=profile: _backtest(p))
        guarded(f"http: memory accept/reject ({profile})", lambda p=profile: _memory(p))
        guarded(
            f"http: web chat refuses cleanly without LLM ({profile})", lambda p=profile: _chat(p)
        )
    profile = PROFILES[0]
    guarded(
        "http: non-operator reads ok, every action 403 not_operator",
        lambda: _viewer(profile, VIEWER, "not_operator"),
    )
    guarded("http: non-operator refusals are audited", lambda: _viewer_audited(profile))
    guarded(
        "http: tagged node reads ok, every action 403 tagged_node",
        lambda: _viewer(profile, TAGGED, "tagged_node"),
    )
    guarded(
        "http: non-tailnet peer 192.168.77.2 gets no answer",
        lambda: _silent(OUTSIDER, True, "192.168.77.2 (IPAddressDeny)"),
    )
    guarded(
        "http: Pi's own tailnet address gets no answer (app peer check)",
        lambda: _silent(PI_IP, False, "own address 100.100.1.1"),
    )
