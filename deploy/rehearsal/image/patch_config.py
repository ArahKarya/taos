"""Gabungkan override YAML ke config.yaml profil (gladi bersih). Dict digabung rekursif, nilai lain
(termasuk list) diganti. Dijalankan sebagai user `taos` dengan Python venv /opt/taos (pyyaml).

    patch_config.py <config.yaml> <override.yaml>
"""

import os
import sys
from pathlib import Path

import yaml


def merge(base: object, extra: object) -> object:
    if isinstance(base, dict) and isinstance(extra, dict):
        out = dict(base)
        for key, value in extra.items():
            out[key] = merge(base.get(key), value) if key in base else value
        return out
    return extra


def main() -> int:
    target, override = Path(sys.argv[1]), Path(sys.argv[2])
    current = yaml.safe_load(target.read_text("utf-8")) or {}
    merged = merge(current, yaml.safe_load(override.read_text("utf-8")) or {})
    tmp = target.with_name(f".{target.name}.rehearsal")
    tmp.write_text(yaml.safe_dump(merged, sort_keys=False), encoding="utf-8")
    os.chmod(tmp, os.stat(target).st_mode & 0o777)
    tmp.replace(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
