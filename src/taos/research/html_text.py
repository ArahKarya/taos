"""Ekstraksi teks HTML dengan stdlib (tanpa dependensi): judul dan isi utama halaman.

Bagian yang hampir selalu bukan isi (script, style, navigasi, footer, form) dibuang. Hasilnya
sederhana tetapi deterministik dan cukup untuk berita dan pengumuman.
"""

import re
from html.parser import HTMLParser

_SKIP = frozenset({"script", "style", "noscript", "nav", "footer", "header", "form", "svg",
                   "iframe", "aside", "template", "button"})  # fmt: skip
_BLOCK = frozenset({"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr",
                    "section", "article", "blockquote", "pre", "td"})  # fmt: skip
_SPACES = re.compile(r"[ \t\r\f\v]+")
_LINES = re.compile(r"\n\s*\n+")
_CHALLENGE = re.compile(
    r"just a moment|access denied|attention required|verify you are human|"
    r"checking your browser|enable javascript and cookies|captcha|security check",
    re.IGNORECASE,
)
_LOGIN_ONLY = re.compile(r"^(sign in|log in|login|sign up|register)\b", re.IGNORECASE)


class _Extractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title = ""
        self.parts: list[str] = []
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        if tag in _SKIP:
            self._skip += 1
        elif tag == "title":
            self._in_title = True
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP and self._skip:
            self._skip -= 1
        elif tag == "title":
            self._in_title = False
        elif tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title += data
        elif not self._skip:
            self.parts.append(data)


def extract(html: str) -> tuple[str, str]:
    """(judul, teks) dari HTML."""
    parser = _Extractor()
    parser.feed(html)
    parser.close()
    text = _SPACES.sub(" ", "".join(parser.parts))
    text = "\n".join(line.strip() for line in text.split("\n"))
    return parser.title.strip(), _LINES.sub("\n\n", text).strip()


def unreadable(title: str, text: str) -> str | None:
    """Alasan halaman tidak terbaca (tantangan anti-bot, kosong, hanya ajakan login), atau None."""
    if not text or text == title:
        return "page has no readable text"
    if _CHALLENGE.search(title) or (len(text) < 400 and _CHALLENGE.search(text)):
        return "anti-bot challenge page"
    if len(text) < 200 and _LOGIN_ONLY.search(text):
        return "page only asks to log in"
    return None
