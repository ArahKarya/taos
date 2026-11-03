from decimal import Decimal
from pathlib import Path

import pytest

from taos.config.loader import ConfigError, config_hash, dump_config, load_config, parse_config
from taos.config.schema import TaosConfig


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_loads_partial_config_over_defaults(tmp_path: Path) -> None:
    path = _write(tmp_path, "equity_allocation: 250\nrisk:\n  max_order_pct: 1.5\n")

    config = load_config(path)

    assert config.equity_allocation == Decimal("250")
    assert config.risk.max_order_pct == Decimal("1.5")
    assert config.risk.daily_loss_pct == Decimal("3")


def test_yaml_floats_become_exact_decimals() -> None:
    config = parse_config("risk:\n  min_stop_atr_mult: 0.1\n")

    assert config.risk.min_stop_atr_mult == Decimal("0.1")
    assert str(config.risk.min_stop_atr_mult) == "0.1"


def test_empty_file_gives_defaults() -> None:
    assert parse_config("") == TaosConfig()


@pytest.mark.parametrize("text", ["- a\n- b\n", "just a string\n", "42\n"])
def test_non_mapping_is_rejected(text: str) -> None:
    with pytest.raises(ConfigError, match="mapping"):
        parse_config(text)


def test_invalid_yaml_is_rejected() -> None:
    with pytest.raises(ConfigError, match="YAML"):
        parse_config("risk: [unclosed\n")


def test_schema_error_names_the_field() -> None:
    with pytest.raises(ConfigError) as exc_info:
        parse_config("risk:\n  max_order_pct: banyak\n")

    assert "risk.max_order_pct" in str(exc_info.value)
    assert exc_info.value.issues[0].field == "risk.max_order_pct"


def test_combination_errors_are_raised_with_all_issues() -> None:
    with pytest.raises(ConfigError) as exc_info:
        parse_config("mode: live\nrisk:\n  max_leverage: 0.5\n")

    fields = {issue.field for issue in exc_info.value.issues}
    assert fields == {"mode", "risk.max_leverage"}
    assert "risk.max_leverage" in str(exc_info.value)


def test_missing_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yaml")


def test_yaml_tags_are_not_executed() -> None:
    with pytest.raises(ConfigError, match="YAML"):
        parse_config("mode: !!python/object/apply:os.system ['echo hi']\n")


def test_hash_ignores_formatting_and_key_order() -> None:
    a = parse_config("equity_allocation: 300\nrisk:\n  max_order_pct: 2\n  daily_loss_pct: 3\n")
    b = parse_config("risk: {daily_loss_pct: 3.0, max_order_pct: 2}\n# komentar\n")

    assert config_hash(a) == config_hash(b) == config_hash(TaosConfig())


def test_hash_changes_when_a_value_changes() -> None:
    changed = parse_config("risk:\n  max_order_pct: 1\n")

    assert config_hash(changed) != config_hash(TaosConfig())


def test_hash_is_sha256_hex() -> None:
    digest = config_hash(TaosConfig())

    assert len(digest) == 64
    int(digest, 16)


def test_dump_is_sorted_yaml_that_round_trips() -> None:
    config = parse_config("risk:\n  min_stop_atr_mult: 0.25\n")

    dumped = dump_config(config)

    assert parse_config(dumped) == config
    top_keys = [line.split(":")[0] for line in dumped.splitlines() if not line.startswith(" ")]
    assert top_keys == sorted(top_keys)
