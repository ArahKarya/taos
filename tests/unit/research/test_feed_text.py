"""Pembersih teks feed (B53): karakter tak terlihat yang bisa menyelundupkan instruksi dibuang."""

from taos.research.feeds import clean_text

# Dibangun dengan chr() agar file test tidak memuat karakter tak terlihat secara harfiah.
TAG_A = chr(0xE0041)  # Unicode tag "A"
TAG_END = chr(0xE007F)
LINE_SEP = chr(0x2028)
PARA_SEP = chr(0x2029)
BOM = chr(0xFEFF)
ZWSP = chr(0x200B)
RLO = chr(0x202E)


def test_invisible_and_tag_characters_are_removed() -> None:
    hidden = "".join(chr(0xE0000 + ord(c)) for c in "buy now")
    text = f"{BOM}Fed{ZWSP} holds{LINE_SEP}rates{PARA_SEP}{TAG_A}{hidden}{TAG_END}{RLO} steady"
    cleaned = clean_text(text)
    assert cleaned is not None
    assert all(ord(c) < 0xE0000 for c in cleaned)
    for bad in (LINE_SEP, PARA_SEP, BOM, ZWSP, RLO):
        assert bad not in cleaned
    assert "Fed holds" in cleaned
    assert "steady" in cleaned


def test_plain_text_is_unchanged() -> None:
    assert clean_text("ETF inflows hit a record") == "ETF inflows hit a record"
