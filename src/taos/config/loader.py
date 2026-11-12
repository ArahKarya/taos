"""Muat `config.yaml`, validasi skema + kombinasi, dan hitung hash config ternormalisasi."""

import hashlib
import re
from collections.abc import Hashable
from decimal import Decimal
from pathlib import Path, PurePath
from typing import Any, cast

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


class _StrictSafeLoader(yaml.SafeLoader):
    """SafeLoader yang lebih ketat untuk config risiko.

    - float dikembalikan sebagai teks agar menjadi `Decimal` yang persis;
    - integer hanya bentuk desimal biasa (YAML 1.1 juga menerima `1:30` = 90, `0x10`, `1_0`);
    - kunci ganda ditolak, karena di YAML biasa nilai terakhir menang diam-diam.
    """

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            key: Hashable = self.construct_object(key_node, deep=deep)  # pyright: ignore[reportUnknownMemberType]
            if key in seen:
                raise yaml.constructor.ConstructorError(
                    None, None, f"duplicate key {key!r}", key_node.start_mark
                )
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


_PLAIN_INT = re.compile(r"^[-+]?[0-9]+$")


def _float_as_text(loader: yaml.SafeLoader, node: yaml.Node) -> str:
    return str(loader.construct_scalar(node))  # pyright: ignore[reportArgumentType]


def _plain_int(loader: yaml.SafeLoader, node: yaml.Node) -> int:
    text = str(loader.construct_scalar(node))  # pyright: ignore[reportArgumentType]
    if not _PLAIN_INT.match(text):
        raise yaml.constructor.ConstructorError(
            None, None, f"unsupported integer form {text!r}; write a plain number", node.start_mark
        )
    return int(text)


_StrictSafeLoader.add_constructor("tag:yaml.org,2002:float", _float_as_text)
_StrictSafeLoader.add_constructor("tag:yaml.org,2002:int", _plain_int)


def strict_yaml(text: str) -> object:
    """YAML dengan aturan ketat config (dipakai juga frontmatter strategi)."""
    try:
        return yaml.load(text, Loader=_StrictSafeLoader)  # noqa: S506 - SafeLoader turunan
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}") from exc


class _ExactLoader(_StrictSafeLoader):
    """Aturan ketat yang sama, float sebagai `Decimal`: untuk menulis ulang config (U4a) tanpa
    mengubah angka yang bukan bagian perubahan."""


def _float_as_decimal(loader: yaml.SafeLoader, node: yaml.Node) -> object:
    text = str(loader.construct_scalar(node))  # pyright: ignore[reportArgumentType]
    try:
        value = Decimal(text)
    except ArithmeticError:
        return text  # .inf/.nan: skema yang menolak, bukan loader
    return value if value.is_finite() else text


_ExactLoader.add_constructor("tag:yaml.org,2002:float", _float_as_decimal)


def exact_yaml(text: str) -> object:
    """YAML config dengan float sebagai `Decimal` (dipakai penulis setelan web, B61)."""
    try:
        return yaml.load(text, Loader=_ExactLoader)  # noqa: S506 - SafeLoader turunan
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {exc}") from exc


def parse_config(text: str) -> TaosConfig:
    data = strict_yaml(text)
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
    if isinstance(value, PurePath):
        # dashboard.tls_cert/tls_key: safe_dump tidak bisa menulis PosixPath.
        return str(value)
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
