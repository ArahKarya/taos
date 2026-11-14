"""Contoh strategi bawaan untuk blok baru: lolos parse, status draft, memakai blok yang dimaksud;
dan validasi sumber (dashboard) memberi kode `funding` untuk profil spot."""

from pathlib import Path

import pytest

from taos.config.schema import TaosConfig
from taos.skills.loader import SKILL_FILE, parse_strategy
from taos.skills.schema import (
    BollingerReversion,
    DonchianBreakout,
    MacdCross,
    Regime,
    VolTarget,
)
from taos.skills.source_check import check_source

ROOT = Path(__file__).parents[3] / "src/taos/skills/examples"


def _load(name: str):  # type: ignore[no-untyped-def]
    path = ROOT / name / SKILL_FILE
    return parse_strategy(path.read_text(encoding="utf-8"), path)


@pytest.mark.parametrize(
    ("name", "signal"),
    [
        ("bollinger-reversion-1h", BollingerReversion),
        ("donchian-turtle-perps-1d", DonchianBreakout),
        ("macd-cross-vol-target-4h", MacdCross),
    ],
)
def test_new_examples_parse_as_drafts(name: str, signal: type) -> None:
    spec = _load(name).spec

    assert spec.status == "draft"
    assert any(isinstance(s, signal) for s in spec.signals)


def test_example_blocks_cover_vol_target_and_funding() -> None:
    assert isinstance(_load("macd-cross-vol-target-4h").spec.sizing, VolTarget)
    regimes = [s for s in _load("donchian-turtle-perps-1d").spec.signals if isinstance(s, Regime)]
    assert regimes[0].funding_max_pct_hour is not None


def test_source_check_flags_funding_on_a_spot_profile_with_a_dedicated_code() -> None:
    text = (ROOT / "donchian-turtle-perps-1d" / SKILL_FILE).read_text(encoding="utf-8")
    spot = TaosConfig.model_validate({"risk": {"allowlist": {"paper": ["BTC/USDC:USDC"]}}})

    checked = check_source(text, "donchian-turtle-perps-1d", spot)

    assert [p.code for p in checked.errors] == ["funding"]
    perp = TaosConfig.model_validate({
        "venues": {"paper": {"type": "paper", "market": "perp"}},
        "risk": {"allowlist": {"paper": ["BTC/USDC:USDC"]}},
    })  # fmt: skip
    assert check_source(text, "donchian-turtle-perps-1d", perp).valid
