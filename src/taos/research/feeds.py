"""Bersama untuk kanal feed `rss` dan `calendar` (B53): allowlist host, fetch, dan pembersih teks.

Host dicocokkan PERSIS dengan `allowed_hosts` di config (tanpa wildcard dan tanpa subdomain
otomatis), hanya HTTPS, dan pemeriksaan yang sama dijalankan di setiap redirect. Teks feed
dibersihkan dari HTML dan karakter kontrol lalu dipotong; isinya tetap untrusted (NFR-10).
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from taos.config.schema import FeedChannelConfig
from taos.research.dispatch import Call
from taos.research.envelope import truncate
from taos.research.errors import ResearchError
from taos.research.fetch import Response, check_status
from taos.research.html_text import extract
from taos.research.urls import normalize_public_url

TEXT_LIMIT = 2000
TITLE_LIMIT = 300
# Kontrol C0/C1, zero-width, bidi, BOM, dan karakter tag Unicode (bisa menyembunyikan teks).
_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_SEPARATORS = re.compile(r"[\u2028\u2029]")
_SPACES = re.compile(r"[ \t]+")
_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class FeedSettings:
    channel: str  # "rss" / "calendar": dipakai di pesan error yang menunjuk config
    config: FeedChannelConfig
    accept: str


def check_allowed(url: str, settings: FeedSettings) -> None:
    """HTTPS dan host persis di allowlist; dipanggil sebelum request dan di setiap hop."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise ResearchError("invalid_input", f"{settings.channel} feeds must use https")
    host = (parts.hostname or "").rstrip(".").lower()
    if host not in settings.config.allowed_hosts:
        raise ResearchError(
            "invalid_input",
            f"host {host or '?'} is not in research.{settings.channel}.allowed_hosts;"
            " the operator must add it explicitly",
        )


def fetch_feed(args: Mapping[str, object], call: Call, settings: FeedSettings) -> Response:
    url = normalize_public_url(str(args["url"]))
    check_allowed(url, settings)
    response = call.fetcher.get(
        url,
        timeout_s=min(call.remaining(), float(settings.config.timeout_s)),
        max_bytes=settings.config.max_bytes,
        headers={"Accept": settings.accept},
        hop_check=lambda hop: check_allowed(hop, settings),
    )
    check_status(response)
    return response


def item_limit(args: Mapping[str, object], config: FeedChannelConfig) -> int:
    raw = args.get("limit")
    wanted = raw if isinstance(raw, int) else config.max_items
    return max(1, min(wanted, config.max_items))


def clean_text(value: str, limit: int = TEXT_LIMIT) -> str | None:
    """Teks polos dari isi feed: HTML dibuang, karakter kontrol/bidi dihapus, lalu dipotong."""
    text = value
    if "<" in text and ">" in text:
        _title, text = extract(f"<body>{text}</body>")
    text = _SEPARATORS.sub(" ", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = _CONTROL.sub("", text)
    text = _SPACES.sub(" ", text)
    text = _LINES.sub("\n\n", "\n".join(line.strip() for line in text.split("\n"))).strip()
    return truncate(text, limit) if text else None


def safe_link(value: str) -> str | None:
    """Tautan item hanya bila URL http(s) publik; selain itu (javascript:, data:, lokal) dibuang."""
    if not value:
        return None
    try:
        return (
            normalize_public_url(value)
            if value.lower().startswith(("http://", "https://"))
            else None
        )
    except ResearchError:
        return None
