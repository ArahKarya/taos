"""Muat `config.yaml`, validasi skema + kombinasi, dan hitung hash config ternormalisasi."""

import hashlib
from decimal import Decimal
from pathlib import Path
from typing import cast

import yaml
from pydantic import ValidationError

from taos.config.schema import TaosConfig
from taos.config.validate import ConfigIssue, validate_combinations


class ConfigError(Exception):
    """Config tidak valid. `issues` menyebut field dan alasannya."""

    def __init__(self, message: str, issues: tuple[ConfigIssue, ...] = ()) -> None:
        self.issues = issues
        details = "".join(f"\n  - {issue}" for issue in issues)
        super().__init__(f"{message}{details}")


class _DecimalSafeLoader(yaml.SafeLoader):
    """SafeLoader yang mengembalikan float YAML sebagai teks agar menjadi Decimal yang persis."""


def _float_as_text(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    return str(loader.construct_scalar(node))  # pyright: ignore[reportArgumentType]


_DecimalSafeLoader.add_constructor("tag:yaml.org,2002:float", _float_as_text)


def parse_config(text: str) -> TaosConfig:
    try:
        data: object = yaml.load(text, Loader=_DecimalSafeLoader)  # noqa: S506 - SafeLoader turunan
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("config.yaml must contain a mapping at the top level")
    try:
        config = TaosConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError("config does not match the schema", _schema_issues(exc)) from None
    issues = validate_combinations(config)
    if issues:
        raise ConfigError("config has invalid combinations", tuple(issues))
    return config


def load_config(path: Path) -> TaosConfig:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"config file not found: {path}") from None
    return parse_config(text)


def _schema_issues(exc: ValidationError) -> tuple[ConfigIssue, ...]:
    issues: list[ConfigIssue] = []
    for error in exc.errors(include_url=False, include_input=False):
        field = ".".join(str(part) for part in error["loc"]) or "(root)"
        issues.append(ConfigIssue(field, error["msg"]))
    return tuple(issues)


def _normalise(value: object) -> object:
    if isinstance(value, Decimal):
        # 3, 3.0, dan 3.00 harus menghasilkan hash yang sama.
        return format(value.normalize(), "f")
    if isinstance(value, dict):
        mapping = cast("dict[object, object]", value)
        return {str(k): _normalise(v) for k, v in mapping.items()}
    if isinstance(value, (list, tuple)):
        items = cast("list[object] | tuple[object, ...]", value)
        return [_normalise(v) for v in items]
    return value


def dump_config(config: TaosConfig) -> str:
    """YAML ternormalisasi: kunci terurut, Decimal sebagai teks tanpa nol berlebih."""
    data = _normalise(config.model_dump(mode="python"))
    return yaml.safe_dump(data, sort_keys=True, allow_unicode=True, default_flow_style=False)


def config_hash(config: TaosConfig) -> str:
    return hashlib.sha256(dump_config(config).encode("utf-8")).hexdigest()
