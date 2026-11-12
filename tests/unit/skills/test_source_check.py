"""U4b (B62): validasi SKILL.md berstruktur (nomor baris) dan aturan edit menurut status."""

from decimal import Decimal

from taos.config.schema import TaosConfig
from taos.skills.source_check import (
    check_source,
    current_status,
    edit_mode,
    loosens,
    raw_field,
)

TEXT = """\
---
name: demo-trend
description: test
version: 1.0.0
status: draft
signals:
  - { type: ema_cross, fast: 20, slow: 50 }
stop: { type: atr_stop, period: 14, mult: 2 }
sizing: { type: risk_per_trade, pct: 0.5 }
symbols: [BTC/USDT]
timeframe: 4h
schedule: "5 */4 * * *"
---
# Playbook
"""


def _config() -> TaosConfig:
    return TaosConfig.model_validate({"risk": {"allowlist": {"paper": ["BTC/USDT"]}}})


def test_valid_text_has_no_errors_and_a_hash() -> None:
    checked = check_source(TEXT, "demo-trend", _config())

    assert checked.valid
    assert len(checked.sha256) == 64
    assert checked.strategy is not None


def test_yaml_error_points_at_the_file_line() -> None:
    broken = TEXT.replace("timeframe: 4h", "timeframe: [4h")
    checked = check_source(broken, "demo-trend", _config())

    assert checked.errors[0].code == "yaml"
    assert checked.errors[0].line is not None
    assert 11 <= checked.errors[0].line <= 13
    assert "[4h" not in checked.errors[0].message  # tanpa cuplikan isi


def test_schema_error_has_path_and_line() -> None:
    checked = check_source(TEXT.replace("fast: 20", "fast: 70"), "demo-trend", _config())

    assert checked.errors[0].code == "schema"
    assert checked.errors[0].line == 7
    assert checked.errors[0].path is not None
    assert checked.errors[0].path.startswith("signals.0")


def test_loosening_override_is_a_dry_run_error_on_its_line() -> None:
    text = TEXT.replace(
        'schedule: "5 */4 * * *"', 'schedule: "5 */4 * * *"\nrisk_overrides:\n  max_order_pct: 50'
    )
    checked = check_source(text, "demo-trend", _config())

    assert [e.code for e in checked.errors] == ["risk_overrides"]
    assert checked.errors[0].line == 14
    assert checked.errors[0].path == "risk_overrides.max_order_pct"
    assert loosens(checked.errors)


def test_tightening_override_passes() -> None:
    text = TEXT.replace(
        'schedule: "5 */4 * * *"', 'schedule: "5 */4 * * *"\nrisk_overrides: {max_order_pct: 1}'
    )
    checked = check_source(text, "demo-trend", _config())

    assert checked.valid
    assert checked.strategy is not None
    assert checked.strategy.spec.risk_overrides == {"max_order_pct": Decimal(1)}


def test_parse_only_skips_the_dry_run_and_missing_config_fails_closed() -> None:
    off_list = TEXT.replace("[BTC/USDT]", "[ETH/USDT]")

    assert check_source(off_list, "demo-trend", None, dry=False).valid
    assert check_source(off_list, "demo-trend", _config()).errors[0].code == "symbols"
    assert check_source(TEXT, "demo-trend", None).errors[0].code == "config"


def test_name_folder_size_and_control_characters() -> None:
    assert check_source(TEXT, "other", None, dry=False).errors[0].code == "name"
    assert check_source(TEXT + "x" * 20_000, "demo-trend", None).errors[0].code == "too_large"
    assert check_source(TEXT + "\x00", "demo-trend", None).errors[0].code == "encoding"
    assert check_source("# no fence", "demo-trend", None).errors[0].code == "frontmatter"


def test_edit_mode_follows_the_file_status() -> None:
    assert edit_mode("draft") == ("file", None)
    assert edit_mode("active") == ("staged", None)
    assert edit_mode("watch") == ("staged", None)
    assert edit_mode("archived") == ("refused", "archived")
    assert edit_mode(None) == ("staged", None)  # tak dikenal = fail-closed


def test_status_of_a_broken_file_comes_from_the_raw_line() -> None:
    broken = TEXT.replace("fast: 20", "fast: 70").replace("status: draft", "status: active")

    assert current_status(broken, "demo-trend") == "active"
    assert raw_field(broken.replace("status: active", 'status: "active"'), "status") is None
    assert current_status(TEXT, "demo-trend") == "draft"
