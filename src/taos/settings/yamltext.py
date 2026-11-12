"""Tulis ulang `config.yaml` dari YAML terurai (U4a): urutan kunci tetap, angka persis.

Komentar dan baris kosong TIDAK dipertahankan (tanpa ruamel); berkas mendapat komentar kepala yang
menyebut backup yang masih memuat komentar lama.
"""

import re
from decimal import Decimal
from typing import Any, cast

import yaml

from taos.config.loader import ConfigError, exact_yaml

_INT_TEXT = re.compile(r"-?[0-9]+")


class _Dumper(yaml.SafeDumper):
    pass


def _decimal(dumper: yaml.SafeDumper, value: Decimal) -> yaml.ScalarNode:
    text = format(value, "f")
    # "3" akan dibaca ulang sebagai int (tetap Decimal persis di skema); tag yang cocok dengan
    # resolusi implisit = tanpa `!!float` di berkas.
    tag = "tag:yaml.org,2002:int" if _INT_TEXT.fullmatch(text) else "tag:yaml.org,2002:float"
    return dumper.represent_scalar(tag, text)  # pyright: ignore[reportUnknownMemberType]


_Dumper.add_representer(Decimal, _decimal)


def load_raw(text: str) -> dict[str, Any]:
    data = exact_yaml(text)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError("config.yaml must contain a mapping at the top level")
    return {str(k): v for k, v in cast("dict[object, Any]", data).items()}


# U5 (B63): promosi hanya mengganti NILAI baris `mode:` pertama; komentar (juga di baris itu) dan
# isi lain tetap, berbeda dengan `dump_raw` yang menulis ulang seluruh berkas.
_MODE_LINE = re.compile(r"^(mode:[ \t]*)[^\s#]+", re.MULTILINE)


def mode_text(original: str, mode: str) -> str:
    """Teks config dengan nilai baris `mode:` pertama diganti (atau ditambahkan di atas)."""
    if _MODE_LINE.search(original):
        return _MODE_LINE.sub(rf"\g<1>{mode}", original, count=1)
    return f"mode: {mode}\n{original}"


def dump_raw(data: dict[str, Any], backup_name: str | None) -> str:
    body = yaml.dump(data, Dumper=_Dumper, sort_keys=False, allow_unicode=True,
                     default_flow_style=False)  # fmt: skip
    note = f"; previous file (with comments): .settings-backup/{backup_name}" if backup_name else ""
    return f"# Written by taos (web settings, U4a){note}\n{body}"
