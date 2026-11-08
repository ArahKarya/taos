"""R6 klasifikasi generik, R13 persistensi state, R15 status offline."""

import json
import os
from pathlib import Path

import httpx
import pytest

import taos
from taos.research.errors import ResearchError, classify
from taos.research.state import HealthState


def _status_error(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://x.example/")
    return httpx.HTTPStatusError(
        "e", request=request, response=httpx.Response(code, request=request)
    )


@pytest.mark.parametrize(
    ("exc", "code"),
    [
        (_status_error(404), "not_found"),
        (_status_error(429), "rate_limited"),
        (_status_error(502), "upstream_error"),
        (httpx.ReadTimeout("slow"), "timeout"),
        (TimeoutError(), "timeout"),
        (httpx.ConnectError("down"), "upstream_error"),
        (FileNotFoundError("yt-dlp"), "setup_required"),
        (RuntimeError("weird"), "upstream_error"),
    ],
)
def test_generic_classification_never_claims_more_than_the_evidence(
    exc: BaseException, code: str
) -> None:
    result = classify(exc)
    assert result.code == code
    assert result.code != "login_required"


def test_mapped_error_passes_through() -> None:
    original = ResearchError("blocked", "captcha")
    assert classify(original) is original


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_state_survives_restart_and_expires(tmp_path: Path) -> None:
    path = tmp_path / "research_state.json"
    clock = Clock()
    HealthState(path, clock=clock).record_failure("github", "read", "rest", "timeout", None)
    HealthState(path, clock=clock).record_failure("web", "read", "direct", "rate_limited", 30)

    reloaded = HealthState(path, clock=clock)
    assert reloaded.paused("github", "read", "rest") is not None
    assert reloaded.cooldown("web") is not None
    clock.now += 3600
    assert reloaded.paused("github", "read", "rest") is None
    assert reloaded.snapshot() == {"pauses": {}, "cooldowns": {}}


def test_success_clears_the_pause(tmp_path: Path) -> None:
    state = HealthState(tmp_path / "s.json", clock=Clock())
    state.record_failure("github", "read", "rest", "upstream_error", None)
    state.record_success("github", "read", "rest")
    assert state.paused("github", "read", "rest") is None


@pytest.mark.parametrize("content", ["{not json", '["list"]', '{"fingerprint": "0.0.0-old"}'])
def test_corrupt_or_foreign_state_starts_clean(tmp_path: Path, content: str) -> None:
    path = tmp_path / "s.json"
    path.write_text(content)
    assert HealthState(path).snapshot() == {"pauses": {}, "cooldowns": {}}


def test_symlinked_state_is_ignored(tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.json"
    payload = {"fingerprint": taos.__version__, "cooldowns": {"web": [9e12, "rate_limited"]}}
    target.write_text(json.dumps(payload))
    link = tmp_path / "s.json"
    os.symlink(target, link)
    assert HealthState(link).cooldown("web") is None


def test_doctor_statuses(tmp_path: Path) -> None:
    from taos.config.profile import init_profile  # noqa: PLC0415
    from taos.config.schema import TaosConfig  # noqa: PLC0415
    from taos.research.health import channel_statuses  # noqa: PLC0415
    from taos.research.service import STATE_FILE  # noqa: PLC0415

    del tmp_path
    paths = init_profile("demo").paths
    config = TaosConfig.model_validate({"research": {"web_search": True}})
    state = HealthState(paths.root / STATE_FILE)
    state.record_failure("github", "read", "rest", "rate_limited", 60)
    state.record_failure("youtube", "read", "yt-dlp", "timeout", None)

    statuses = {s.channel: s for s in channel_statuses(paths, config, frozenset())}

    assert statuses["github"].status == "cooldown"
    assert statuses["web"].status == "needs_setup"  # pencarian aktif tanpa BRAVE_API_KEY
    assert statuses["youtube"].status in {"degraded", "needs_setup"}
