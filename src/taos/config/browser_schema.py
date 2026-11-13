"""Kanal riset `browser` (B65, docs/specs/R2-browser.md §1): mati secara default, operator saja.

Host: nama domain persis atau `*.domain.tld` (subdomain saja). Wildcard bebas (`*`, `*.com`),
wildcard di atas public suffix / hosting bersama (`*.co.id`, `*.github.io`, lihat
`public_suffix`), literal IP, dan URL ditolak: allowlist adalah batas dokumen yang boleh dibuka.
"""

import ipaddress
import re
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from taos.config.public_suffix import shared_base_reason

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
# Minimal dua label: `binance.com` boleh, `com` tidak; untuk wildcard juga `*.binance.com`.
_DOMAIN = re.compile(rf"^{_LABEL}(?:\.{_LABEL})+$")


def host_entry(value: str) -> str:
    """Satu entri allowlist yang sudah dinormalkan, atau ValueError."""
    entry = value.strip().lower().rstrip(".")
    wildcard = entry.startswith("*.")
    domain = entry[2:] if wildcard else entry
    if not _DOMAIN.match(domain) or len(domain) > 253:
        raise ValueError(f"host {value!r} must be a domain name or *.domain.tld (no free wildcard)")
    try:
        ipaddress.ip_address(domain)
    except ValueError:
        pass
    else:
        raise ValueError(f"host {value!r} is an IP address; list DNS names")
    if domain.replace(".", "").isdigit():
        raise ValueError(f"host {value!r} looks like an IP address; list DNS names")
    shared = shared_base_reason(domain) if wildcard else None
    if shared is not None:
        raise ValueError(
            f"host {value!r}: {domain} {shared}; a wildcard there matches sites of anyone "
            "(public suffix / shared hosting); list exact hosts instead"
        )
    return f"*.{domain}" if wildcard else domain


def _absolute(value: str | None) -> str | None:
    if value is not None and not value.startswith("/"):
        raise ValueError("chromium_path must be an absolute path")
    return value


class BrowserChannelConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    enabled: bool = Field(default=False, strict=True, description="aktifkan kanal browser (B65)")
    hosts: tuple[Annotated[str, AfterValidator(host_entry)], ...] = Field(
        default=(),
        max_length=50,
        description=(
            "host dokumen yang boleh dibuka: persis atau *.domain.tld; wildcard di atas public "
            "suffix (*.co.id, *.co.uk) atau hosting bersama (*.github.io, *.vercel.app) ditolak, "
            "host persis di sana tetap boleh"
        ),
    )
    chromium_path: Annotated[str | None, AfterValidator(_absolute)] = Field(
        default=None, description="path Chromium; null = cari chromium/chromium-browser/chrome"
    )
    action_timeout_s: int = Field(
        default=20, ge=5, le=60, strict=True, description="tenggat per aksi (detik)"
    )
    session_timeout_s: int = Field(
        default=90, ge=10, le=300, strict=True, description="tenggat per sesi (detik)"
    )
    max_text_chars: int = Field(
        default=20000, ge=2000, le=100000, strict=True, description="teks halaman maks per sesi"
    )

    @model_validator(mode="after")
    def _distinct_hosts(self) -> Self:
        if len(set(self.hosts)) != len(self.hosts):
            raise ValueError("hosts: duplicate entries")
        return self
