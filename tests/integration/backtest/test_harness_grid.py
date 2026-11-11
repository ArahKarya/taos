"""F8 (B48): `--grid path=v1,v2` — jalur titik ke spesifikasi strategi, divalidasi, dibatasi."""

from decimal import Decimal
from pathlib import Path

import pytest

from taos.backtest.grid import MAX_COMBINATIONS, GridError, expand, format_params, parse_grid
from taos.skills.loader import parse_strategy
from tests.integration.backtest import scenario as sc

D = Decimal


def test_parses_axes_and_expands_the_cartesian_product(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)

    axes = parse_grid(["signals.0.lookback=2,3", "stop.pct=5,10"], base.spec)
    variants, skipped = expand(base, axes)

    assert [a.path for a in axes] == ["signals.0.lookback", "stop.pct"]
    assert len(variants) == 4
    assert skipped == ()
    first, last = variants[0], variants[-1]
    assert format_params(first.params) == "signals.0.lookback=2 stop.pct=5"
    assert last.strategy.spec.signals[0].lookback == 3  # type: ignore[union-attr]
    assert last.strategy.spec.stop.pct == D(10)  # type: ignore[union-attr]
    assert base.spec.stop.pct == D(10)  # type: ignore[union-attr]  # base tidak berubah


def test_no_grid_is_a_single_base_variant(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)

    variants, _ = expand(base, parse_grid([], base.spec))

    assert len(variants) == 1
    assert variants[0].params == ()
    assert variants[0].strategy.spec == base.spec


@pytest.mark.parametrize(
    ("spec", "message"),
    [
        ("signals.0.lookback", "path=v1,v2"),
        ("=1,2", "path=v1,v2"),
        ("signals.0.lookback=2,,3", "empty value"),
        ("signals.0.lookback=2,2", "duplicate value"),
        ("signals.5.lookback=2", "unknown path"),
        ("stop.mult=2", "unknown path"),  # strategi memakai pct_stop
        ("stop.pct.x=2", "unknown path"),
        ("name=other", "cannot be swept"),
        ("symbols.0=ETH/USDT", "cannot be swept"),
        ("timeframe=4h", "cannot be swept"),
        ("signals.0.lookback=abc", "signals.0.lookback=abc"),
        ("signals.0.lookback=1", "signals.0.lookback=1"),  # ge=2 di skema
        ("stop.pct=150", "stop.pct=150"),
    ],
)
def test_rejects_invalid_axes(tmp_path: Path, spec: str, message: str) -> None:
    base = sc.strategy(tmp_path)

    with pytest.raises(GridError, match=message):
        parse_grid([spec], base.spec)


def test_rejects_the_same_path_twice(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)

    with pytest.raises(GridError, match="more than once"):
        parse_grid(["stop.pct=5", "stop.pct=10"], base.spec)


def test_refuses_more_combinations_than_the_cap(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)
    lookbacks = ",".join(str(n) for n in range(2, 17))  # 15 nilai
    pcts = ",".join(str(n) for n in range(1, 15))  # 14 nilai: 15 x 14 = 210 > 200

    with pytest.raises(GridError, match=f"210 combinations exceed the limit of {MAX_COMBINATIONS}"):
        parse_grid([f"signals.0.lookback={lookbacks}", f"stop.pct={pcts}"], base.spec)


def test_the_cap_itself_is_allowed(tmp_path: Path) -> None:
    base = sc.strategy(tmp_path)
    lookbacks = ",".join(str(n) for n in range(2, 22))  # 20 nilai
    pcts = ",".join(str(n) for n in range(1, 11))  # 10 nilai: tepat 200

    axes = parse_grid([f"signals.0.lookback={lookbacks}", f"stop.pct={pcts}"], base.spec)

    assert len(expand(base, axes)[0]) == MAX_COMBINATIONS


def test_cross_field_invalid_combinations_are_skipped_with_a_reason(tmp_path: Path) -> None:
    text = sc.SKILL.format(name="ema", mode="script").replace(
        "  - type: breakout\n    lookback: 2", "  - type: ema_cross\n    fast: 5\n    slow: 20"
    )
    path = tmp_path / "ema" / "SKILL.md"
    path.parent.mkdir()
    base = parse_strategy(text, path)

    variants, skipped = expand(
        base, parse_grid(["signals.0.fast=5,10,30", "signals.0.slow=20,40"], base.spec)
    )

    # fast=30 & slow=20 melanggar fast < slow: dilewati, bukan menggagalkan seluruh sweep.
    assert len(variants) == 5
    assert len(skipped) == 1
    assert "signals.0.fast=30 signals.0.slow=20" in skipped[0]
    assert "fast < slow" in skipped[0]
