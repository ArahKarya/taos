"""Snapshot halaman dan tabel tautan bernomor (B65 \u00a73).

Skrip di sini adalah string konstan milik TAOS; model tidak pernah mengirim JavaScript, selector,
atau koordinat. Skrip dijalankan di dunia terisolasi (isolated world), jadi prototipe yang diubah
halaman tidak ikut. Isi yang dikembalikan tetap dikendalikan halaman: diperlakukan untrusted,
dibersihkan, dan dibatasi di sisi Python juga.
"""

import json
import re
from dataclasses import dataclass
from typing import cast
from urllib.parse import urlsplit

from taos.research.browser.hosts import HostAllowlist
from taos.research.envelope import Item, truncate

MAX_LINKS = 80
MAX_LINK_TEXT = 120
MAX_TITLE = 300
MAX_RAW_TEXT = 200_000
_DISPLAY_WIDTH = 60
_HREF_DISPLAY = 140

# Teks terlihat: viewport + setengah layar di bawahnya; elemen tersembunyi (display/visibility/
# opacity) dilewati. Tautan: hanya http(s) yang terlihat di wilayah yang sama.
SNAPSHOT_SCRIPT = r"""
(() => {
  const MAX_TEXT = 200000, MAX_LINKS = 200, MAX_NODES = 20000;
  const h = window.innerHeight || 800, bottom = h * 1.5;
  const SKIP = 'script,style,noscript,template,svg,canvas,iframe,object';
  const BLOCK = 'p,div,li,h1,h2,h3,h4,h5,h6,tr,td,th,section,article,pre,blockquote,dd,dt,' +
                'header,footer,main,nav,aside,form,table,ul,ol,figcaption,label,button';
  const seen = new Map();
  const shown = (el) => {
    if (seen.has(el)) return seen.get(el);
    let ok = true;
    if (el.closest(SKIP)) ok = false;
    else if (el.checkVisibility) ok = el.checkVisibility({checkOpacity: true,
                                                          checkVisibilityCSS: true});
    else { const s = getComputedStyle(el); ok = s.display !== 'none' && s.visibility !== 'hidden'; }
    seen.set(el, ok);
    return ok;
  };
  const inView = (r) => r.width > 0 && r.height > 0 && r.bottom > 0 && r.top < bottom;
  const parts = [];
  let size = 0, nodes = 0, lastBlock = null;
  const root = document.body || document.documentElement;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  while (walker.nextNode() && size < MAX_TEXT && nodes < MAX_NODES) {
    nodes += 1;
    const node = walker.currentNode, text = node.nodeValue.replace(/\s+/g, ' ').trim();
    const parent = node.parentElement;
    if (!text || !parent || !shown(parent)) continue;
    range.selectNodeContents(node);
    if (!inView(range.getBoundingClientRect())) continue;
    const block = parent.closest(BLOCK);
    parts.push(block !== lastBlock ? '\n' + text : ' ' + text);
    lastBlock = block;
    size += text.length + 1;
  }
  const links = [], hrefs = new Set();
  for (const a of document.querySelectorAll('a[href]')) {
    if (links.length >= MAX_LINKS) break;
    if (a.protocol !== 'http:' && a.protocol !== 'https:') continue;
    if (!shown(a) || !inView(a.getBoundingClientRect())) continue;
    const label = (a.innerText || a.getAttribute('aria-label') || a.title || '')
      .replace(/\s+/g, ' ').trim().slice(0, 120);
    if (hrefs.has(a.href + '\u0000' + label)) continue;
    hrefs.add(a.href + '\u0000' + label);
    links.push({text: label, href: a.href});
  }
  return JSON.stringify({title: document.title || '', url: location.href,
                         text: parts.join('').slice(0, MAX_TEXT), links: links});
})()
"""

SCROLL_SCRIPTS = {
    "down": "window.scrollBy(0, Math.round((window.innerHeight || 800) * 0.9)); true",
    "up": "window.scrollBy(0, -Math.round((window.innerHeight || 800) * 0.9)); true",
}

# Kontrol C0/C1, zero-width, bidi, BOM, dan karakter tag Unicode (bisa menyembunyikan teks).
_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\U000e0000-\U000e007f]"
)
_SPACES = re.compile(r"[ \t\u2028\u2029]+")
_LINES = re.compile(r"\n{3,}")


@dataclass(frozen=True)
class Link:
    n: int
    text: str
    href: str
    blocked: bool


@dataclass(frozen=True)
class Snapshot:
    title: str
    url: str
    text: str
    links: tuple[Link, ...]


def clean(value: str) -> str:
    text = _CONTROL.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    lines = (_SPACES.sub(" ", line).strip() for line in text.split("\n"))
    return _LINES.sub("\n\n", "\n".join(lines)).strip()


def _field(data: dict[str, object], name: str, limit: int) -> str:
    value = data.get(name)
    return clean(value[:limit]) if isinstance(value, str) else ""


def parse_snapshot(raw: object, allowlist: HostAllowlist) -> Snapshot:
    """Snapshot dari keluaran skrip; bentuk yang tak terbaca menjadi halaman kosong."""
    try:
        value: object = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        value = None
    if not isinstance(value, dict):
        return Snapshot("", "", "", ())
    data = cast("dict[str, object]", value)
    links_raw = data.get("links")
    rows = cast("list[object]", links_raw) if isinstance(links_raw, list) else []
    return Snapshot(
        _field(data, "title", MAX_TITLE),
        _field(data, "url", 4096),
        _field(data, "text", MAX_RAW_TEXT),
        _links(rows, allowlist),
    )


def _links(rows: list[object], allowlist: HostAllowlist) -> tuple[Link, ...]:
    links: list[Link] = []
    for row in rows:
        if len(links) >= MAX_LINKS:
            break
        if not isinstance(row, dict):
            continue
        entry = cast("dict[str, object]", row)
        text, href = entry.get("text"), entry.get("href")
        if not isinstance(text, str) or not isinstance(href, str):
            continue
        host = _http_host(href)
        if host is None:
            continue
        label = clean(text)[:MAX_LINK_TEXT]
        links.append(Link(len(links) + 1, label, href, blocked=not allowlist.allows(host)))
    return tuple(links)


def _http_host(href: str) -> str | None:
    if len(href) > 4096 or _CONTROL.search(href) or any(c.isspace() for c in href):
        return None
    try:
        parts = urlsplit(href)
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or "@" in parts.netloc:
        return None
    return (parts.hostname or "").rstrip(".").lower() or None


def render_table(links: tuple[Link, ...]) -> str:
    if not links:
        return "(no links)"
    width = min(_DISPLAY_WIDTH, max(len(link.text or "(no text)") for link in links))
    rows: list[str] = []
    for link in links:
        label = (link.text or "(no text)")[:width].ljust(width)
        target = link.href.removeprefix("https://")
        if len(target) > _HREF_DISPLAY:
            target = target[: _HREF_DISPLAY - 3] + "..."
        marker = " (blocked host)" if link.blocked else ""
        rows.append(f"[{link.n}] link  {label}  → {target}{marker}")
    return "\n".join(rows)


def snapshot_item(snapshot: Snapshot, *, text_limit: int, step: int, action: str) -> Item:
    body = truncate(snapshot.text, text_limit) or ""
    table = render_table(snapshot.links)
    return Item(
        snapshot.title or None,
        snapshot.url or None,
        None,
        None,
        f"{body}\n\nLinks (follow by number):\n{table}",
        {
            "coverage": "rendered-page",
            "completeness": "visible-region-only",
            "step": step,
            "action": action,
            "links": len(snapshot.links),
        },
    )
