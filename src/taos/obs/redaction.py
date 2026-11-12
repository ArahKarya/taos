"""Satu implementasi redaksi rahasia untuk log penulis, prompt/hasil tool, dan dashboard.

Dua tingkat:
- `redact` (dasar, perilaku lama): rahasia terdaftar, kredensial di URL, bearer, kunci hex/panjang,
  token bot Telegram, nilai query rahasia. Dipakai prompt, memori, hasil tool.
- `redact_log` (ketat, U2 review M1-M3): dasar + nilai kunci BERNAMA rahasia (`*_SECRET=`,
  `secretKey`, `x-api-key:`, `"password": "..."`, `mnemonic ...` sampai akhir baris, skema
  `Authorization`), segmen path URL setelah `/v1/`, `/key/`, `/webhooks/`, dsb. Dipakai filter
  penulis log dan `safe_text` dashboard. Positif palsu yang diterima: nilai `seed:` (seed acak
  backtest), `credentials: <kata>`, `nosig=...`, segmen path ber-huruf+angka >= 8 setelah `/v1/`.

Linear pada masukan adversarial (review H1): setiap pola hanya mulai di awal deretan karakter
(lookbehind), semua kuantor dibatasi kecuali deretan token tunggal yang tidak bisa backtrack
bertingkat. Tidak ada substitusi berantai: setiap pola mencari SPAN di teks asli (grup `s`),
span digabung lalu diganti `***` sekali. Teks panjang diproses per potongan dengan tumpang-tindih
(`_CHUNK`/`_OVERLAP`), jadi rahasia di batas potongan tetap tertangkap.
"""

import re
import threading
from collections.abc import Iterable

REDACTED = "***"
_CHUNK = 8192
_OVERLAP = 2048  # >= panjang maksimum pola berbatas (nama + pemisah + nilai)
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

# Setiap pola: rahasia ada di grup bernama `s`.
BASE: tuple[re.Pattern[str], ...] = (
    # Kredensial userinfo URL: scheme://user:pass@host -> scheme://***@host
    re.compile(r"(?i)(?<![a-z0-9+.\-])[a-z][a-z0-9+.\-]{0,20}://(?P<s>[^/\s@]{1,512})@"),
    re.compile(r"(?i)\bbearer\s{1,10}(?P<s>[A-Za-z0-9._~+/=\-]{1,4096})"),
    re.compile(r"(?<![0-9a-fA-F])(?P<s>[0-9a-fA-F]{64})(?![0-9a-fA-F])"),
    re.compile(r"(?<![A-Za-z0-9_])(?P<s>[A-Za-z0-9]{32,})(?![A-Za-z0-9_])"),
    re.compile(r"(?i)/bot(?P<s>\d{1,20}(?::|%3a)[A-Za-z0-9_\-]{1,200})"),
    re.compile(r"(?i)[?&](?:token|key|secret|signature|password|api_?key)=(?P<s>[^&\s\"']{1,2048})"),
    # Token dengan `_`/`-` >= 32 karakter yang memuat huruf DAN angka; UUID kanonik dikecualikan.
    re.compile(r"(?<![A-Za-z0-9_\-])(?!" + _UUID + r"(?![A-Za-z0-9_\-]))"
               r"(?P<s>(?=[A-Za-z0-9_\-]{0,4096}?\d)(?=[A-Za-z0-9_\-]{0,4096}?[A-Za-z])"
               r"[A-Za-z0-9_\-]{32,})(?![A-Za-z0-9_\-])"),
)  # fmt: skip

_KEYWORDS = (
    r"(?:secret|password|passwd|pass[-_]?phrase|api[-_]?key|access[-_]?key|signing[-_]?key"
    r"|encryption[-_]?key|session[-_]?key|private[-_]?key|mnemonic|seed(?:[-_]?phrase)?"
    r"|credentials?|signature|sig|(?<=[A-Za-z0-9])[-_]?token)"
)
_SUFFIX = r"(?:[-_]?(?:key|id|value|hex|b64|base64|str|raw))?"
# Nama: mulai di awal deretan alfanumerik, prefiks pendek (mis. `my`, `BINANCE_API_` dilewati
# karena pola juga mulai sesudah `_`), kata kunci, akhiran terbatas.
_NAME = r"(?<![A-Za-z0-9])(?P<n>[A-Za-z0-9]{0,24}?" + _KEYWORDS + _SUFFIX + r")"
_BARE_TOKEN = r"(?<![A-Za-z0-9])(?P<n>token)"  # noqa: S105 - pola regex, bukan rahasia
_EQ = r"(?:=|%3[dD]|&#0*61;|&#[xX]0*3[dD];|&equals;)"
_COLON = r"(?::|%3[aA])"
_QUOTE = r"(?:\\?[\"']|&quot;)"
_EOL_KEYS = (
    r"(?<![A-Za-z0-9])(?P<n>[A-Za-z0-9]{0,24}?(?:password|passwd|pass[-_]?phrase|mnemonic"
    r"|seed(?:[-_]?phrase)?|private[-_]?key)" + _SUFFIX + r")"
)

STRICT: tuple[re.Pattern[str], ...] = (
    # Nilai berkutip: sampai kutip penutup (juga JSON ter-escape `\"`).
    re.compile(r"(?i)" + _NAME + _QUOTE + r"?\s{0,3}(?:" + _EQ + "|" + _COLON + r")\s{0,3}"
               + _QUOTE + r"(?P<s>[^\"'\\\r\n&]{1,1024})"),
    re.compile(r"(?i)" + _BARE_TOKEN + _QUOTE + r"\s{0,3}" + _COLON + r"\s{0,3}" + _QUOTE
               + r"(?P<s>[^\"'\\\r\n&]{1,1024})"),
    # Frasa rahasia multi-kata tanpa kutip: sampai akhir baris.
    re.compile(r"(?i)" + _EOL_KEYS + r"\s{0,3}(?:" + _EQ + "|" + _COLON + r")\s{0,3}"
               r"(?![\"'])(?P<s>[^\r\n]{1,1024})"),
    # Nilai satu token.
    re.compile(r"(?i)" + _NAME + r"\s{0,3}(?:" + _EQ + "|" + _COLON + r")\s{0,3}"
               r"(?P<s>[^\s\"',;&}<>]{1,1024})"),
    re.compile(r"(?i)" + _BARE_TOKEN + r"\s{0,3}" + _EQ + r"\s{0,3}(?P<s>[^\s\"',;&}<>]{1,1024})"),
    # Authorization: skema tetap terbaca, kredensial disensor.
    re.compile(r"(?i)\b(?:proxy-)?authorization\s{0,3}[:=]\s{0,3}"
               r"(?:(?:bearer|basic|token|digest|apikey)\s{1,3})?(?P<s>[^\s\"',;]{1,4096})"),
    re.compile(r"(?i)\bapikey\s{1,3}(?P<s>[A-Za-z0-9._~+/=\-]{4,4096})"),
    re.compile(r"(?i)\bbasic\s{1,3}(?P<s>[A-Za-z0-9+/]{8,4096}={0,2})"),
    # Kunci di segmen path URL: hanya segmen huruf+angka >= 8 setelah penanda.
    re.compile(r"(?i)/(?:v\d{1,3}|keys?|tokens?|webhooks?|api[-_]?keys?)/"
               r"(?P<s>(?=[^/\s?#\"']{0,200}?\d)(?=[^/\s?#\"']{0,200}?[A-Za-z])[^/\s?#\"']{8,200})"
               r"(?![^/\s?#\"'])"),
)  # fmt: skip

_secrets_lock = threading.Lock()
_secrets: frozenset[str] = frozenset()


def register_secret(value: str) -> None:
    global _secrets  # noqa: PLW0603 - registri proses tunggal, diganti utuh (bukan dimutasi)
    if not value:
        return
    with _secrets_lock:
        _secrets = _secrets | {value}


def clear_registered_secrets() -> None:
    global _secrets  # noqa: PLW0603
    with _secrets_lock:
        _secrets = frozenset()


def registered_secret_count() -> int:
    return len(_secrets)


def _secret_spans(text: str) -> Iterable[tuple[int, int]]:
    for secret in _secrets:
        start = text.find(secret)
        while start != -1:
            yield start, start + len(secret)
            start = text.find(secret, start + 1)


def _pattern_spans(text: str, patterns: tuple[re.Pattern[str], ...]) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for begin in range(0, max(len(text), 1), _CHUNK):
        window = text[begin : begin + _CHUNK + _OVERLAP]
        for pattern in patterns:
            spans.extend(
                (begin + m.start("s"), begin + m.end("s"))
                for m in pattern.finditer(window)
                if m.end("s") > m.start("s")
            )
        if begin + _CHUNK >= len(text):
            break
    return spans


def _mask(text: str, spans: Iterable[tuple[int, int]]) -> str:
    merged: list[list[int]] = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    if not merged:
        return text
    parts: list[str] = []
    cursor = 0
    for start, end in merged:
        parts.extend((text[cursor:start], REDACTED))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def redact(text: str) -> str:
    """Tingkat dasar (prompt, memori, hasil tool, log lama)."""
    return _mask(text, [*_secret_spans(text), *_pattern_spans(text, BASE)])


def redact_log(text: str) -> str:
    """Tingkat ketat: dasar + kunci bernama rahasia + kunci di path URL (log, dashboard)."""
    spans = [*_secret_spans(text), *_pattern_spans(text, BASE), *_pattern_spans(text, STRICT)]
    return _mask(text, spans)
