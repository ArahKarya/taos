"""Saluran web: baca halaman publik dan (opsional) pencarian web berkunci.

Baca: fetch sendiri + ekstraksi teks stdlib, cadangan reader hosted (Jina) yang dipakai hanya bila
fetch langsung gagal. Pencarian bebas mati secara default (PRD Q6) dan butuh kunci API resmi
(Brave Search). Saluran ini didaftarkan terakhir: penangkap semua URL (R1, R10).
"""

import json
from collections.abc import Mapping
from typing import cast
from urllib.parse import urlsplit, urlunsplit

from taos.research.channel import Action, Channel, Param
from taos.research.dispatch import Call
from taos.research.envelope import Item, iso_from_text, truncate
from taos.research.errors import ResearchError
from taos.research.fetch import check_status
from taos.research.html_text import extract, unreadable
from taos.research.urls import normalize_public_url, with_query

READ_LIMIT = 20_000
PAGE_BYTES = 5 * 1024 * 1024
JINA = "https://r.jina.ai/"
BRAVE = "https://api.search.brave.com/res/v1/web/search"
BRAVE_KEY = "BRAVE_API_KEY"
_TEXTUAL = ("text/html", "text/plain", "application/xhtml", "text/markdown")


def _read_direct(args: Mapping[str, object], call: Call) -> list[Item]:
    url = normalize_public_url(str(args["url"]))
    response = call.fetcher.get(url, timeout_s=call.remaining(), max_bytes=PAGE_BYTES)
    check_status(response)
    content_type = response.headers.get("content-type", "text/html").lower()
    if not content_type.startswith(_TEXTUAL):
        raise ResearchError("upstream_error", f"not a text page ({content_type.split(';')[0]})")
    if content_type.startswith("text/html") or content_type.startswith("application/xhtml"):
        title, text = extract(response.text())
    else:
        title, text = "", response.text().strip()
    return [_page(response.url, title, text, "page-text")]


def _read_jina(args: Mapping[str, object], call: Call) -> list[Item]:
    # Reader pihak ketiga hanya menerima URL publik tanpa query (bisa membawa data sesi), dan
    # hanya untuk host yang memang resolve ke alamat publik (review #52).
    parts = urlsplit(normalize_public_url(str(args["url"])))
    call.fetcher.check_public(parts.hostname or "")
    url = urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    response = call.fetcher.get(
        JINA + url, timeout_s=call.remaining(), max_bytes=PAGE_BYTES,
        headers={"Accept": "text/plain"},
    )  # fmt: skip
    check_status(response)
    text = response.text().strip()
    title = text.split("\n", 1)[0].removeprefix("Title:").strip() if text else ""
    return [_page(url, title, text, "reader-markdown")]


def _page(url: str, title: str, text: str, coverage: str) -> Item:
    problem = unreadable(title, text)
    if problem is not None:
        # Bukan bukti perlu login: hanya isi tidak memadai (R9).
        raise ResearchError(
            "upstream_error", problem, hint="This does not prove a login is needed."
        )
    return Item(
        title or None, url, None, None, truncate(text, READ_LIMIT),
        {"coverage": coverage, "completeness": "unverified"},
    )  # fmt: skip


def _search_brave(args: Mapping[str, object], call: Call) -> list[Item]:
    if not call.secrets.has(BRAVE_KEY):
        raise ResearchError("setup_required", f"web search needs {BRAVE_KEY} in the profile .env")
    limit = int(str(args["limit"]))
    url = with_query(BRAVE, {"q": str(args["query"]), "count": str(limit)})
    response = call.fetcher.get(
        url, timeout_s=call.remaining(), max_bytes=1024 * 1024,
        headers={"Accept": "application/json", "X-Subscription-Token": call.secrets.get(BRAVE_KEY)},
    )  # fmt: skip
    check_status(response)
    try:
        data: object = json.loads(response.body)
    except ValueError:
        raise ResearchError("upstream_error", "search provider sent an unreadable reply") from None
    web = cast("dict[str, object]", data).get("web") if isinstance(data, dict) else None
    results = cast("dict[str, object]", web).get("results") if isinstance(web, dict) else None
    rows = cast("list[object]", results) if isinstance(results, list) else []
    items: list[Item] = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        r = cast("dict[str, object]", row)
        items.append(
            Item(
                _str(r.get("title")),
                _str(r.get("url")),
                None,
                iso_from_text(r.get("page_age")),
                _str(r.get("description")),
                {"coverage": "search-snippet"},
            )
        )
    return items


def _str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def web_channel(*, search_enabled: bool) -> Channel:
    read = Action(
        "read",
        "Read the text of a public web page (news, exchange announcements, regulation).",
        (Param("url", "Public http(s) URL", required=True),),
        (("direct", _read_direct), ("jina", _read_jina)),
        probe={"url": "https://www.binance.com/en/support/announcement"},
    )
    actions = [read]
    if search_enabled:
        actions.insert(
            0,
            Action(
                "search",
                "Search the web; results are snippets, not full pages.",
                (
                    Param("query", "Search words (no positions, sizes, or secrets)", True),
                    Param("limit", "Max results", type="integer", default=5, maximum=10),
                ),
                (("brave", _search_brave),),
                probe={"query": "bitcoin etf flows"},
            ),
        )
    return Channel(
        "web",
        "Public web pages; optional keyed web search",
        "builtin",
        tuple(actions),
        optional_secrets=frozenset({BRAVE_KEY}) if search_enabled else frozenset(),
        cache_ttl_s=600,
        limits=(
            "Reads the visible text of one public page; no login, no JavaScript rendering, no "
            "images. Search returns snippets only and is off unless enabled with a key."
        ),
    )
