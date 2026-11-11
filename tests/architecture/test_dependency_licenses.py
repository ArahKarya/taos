"""Tidak ada dependensi terpasang yang berlisensi GPL, LGPL, atau AGPL (NFR-09).

Lisensi yang tidak bisa ditentukan juga gagal (fail-closed); tambahkan ke `REVIEWED` hanya
setelah lisensinya diperiksa manual.
"""

import re
from importlib.metadata import Distribution, distributions

import pytest

OWN_PACKAGE = "taos"
# nama paket (huruf kecil) -> lisensi hasil pemeriksaan manual
REVIEWED: dict[str, str] = {
    # Wheel tanpa metadata lisensi; berkas LICENSE di dist-info = Apache License 2.0
    # (repo kevinheavey/solders). Dipakai signer Solana (F7-2).
    "solders": "Apache-2.0",
    # Dependensi solders, tanpa metadata lisensi; repo kevinheavey/jsonalias berlisensi MIT.
    "jsonalias": "MIT",
}
COPYLEFT = re.compile(
    r"\b(A|L)?GPL|GNU\s+(Affero\s+|Lesser\s+|Library\s+)?General\s+Public", re.IGNORECASE
)


def license_text(dist: Distribution) -> str:
    meta = dist.metadata
    parts = [meta.get("License-Expression") or "", meta.get("License") or ""]
    parts += [c for c in (meta.get_all("Classifier") or []) if c.startswith("License ::")]
    return " | ".join(part for part in parts if part.strip())


def is_copyleft(text: str) -> bool:
    return COPYLEFT.search(text) is not None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("GPL-3.0-or-later", True),
        ("LGPL-2.1-only", True),
        ("AGPL-3.0", True),
        ("License :: OSI Approved :: GNU General Public License v3 (GPLv3)", True),
        ("License :: OSI Approved :: GNU Lesser General Public License v2 (LGPLv2)", True),
        ("MIT", False),
        ("Apache-2.0 OR BSD-2-Clause", False),
        ("License :: OSI Approved :: BSD License", False),
    ],
)
def test_copyleft_detector(text: str, expected: bool) -> None:
    assert is_copyleft(text) is expected


def _installed() -> list[Distribution]:
    return [d for d in distributions() if d.metadata["Name"].lower() != OWN_PACKAGE]


def test_no_copyleft_dependencies() -> None:
    offenders = {
        d.metadata["Name"]: license_text(d) for d in _installed() if is_copyleft(license_text(d))
    }

    assert offenders == {}, f"copyleft dependencies installed: {offenders}"


def test_every_dependency_has_a_known_license() -> None:
    unknown = sorted(
        d.metadata["Name"]
        for d in _installed()
        if not license_text(d) and d.metadata["Name"].lower() not in REVIEWED
    )

    assert unknown == [], f"license could not be determined, review manually: {unknown}"


def test_scan_sees_runtime_dependencies() -> None:
    names = {d.metadata["Name"].lower() for d in _installed()}

    assert {"pydantic", "pyyaml", "typer", "python-dotenv"} <= names
