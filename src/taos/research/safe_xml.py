"""Parser XML stdlib yang aman untuk feed tak tepercaya (B53).

Dibangun langsung di atas expat agar setiap jalur berbahaya ditutup di level parser, bukan dengan
mencari teks di byte mentah (yang lolos bila dokumen dikodekan UTF-16):

- deklarasi DOCTYPE ditolak saat terlihat, jadi entitas internal (billion laughs) maupun eksternal
  (XXE, `SYSTEM "file:..."`) tidak pernah dideklarasikan; entitas parameter tidak diproses;
- referensi entitas eksternal dan entitas tak terdefinisi menggagalkan parse;
- jumlah elemen, kedalaman, dan total teks dibatasi.

Hasilnya pohon `Node` immutable dengan nama tag lokal (namespace dibuang) huruf kecil.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from xml.parsers import expat

from taos.research.errors import ResearchError

MAX_NODES = 20_000
MAX_DEPTH = 64
MAX_TEXT = 4_000_000  # karakter total di seluruh dokumen
_NS = "\x1f"  # pemisah namespace expat; tidak muncul di nama tag yang sah


@dataclass(frozen=True)
class Node:
    tag: str
    attrs: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))
    text: str = ""
    children: tuple["Node", ...] = ()

    def find(self, *tags: str) -> "Node | None":
        """Anak langsung pertama dengan salah satu tag."""
        return next((c for c in self.children if c.tag in tags), None)

    def all(self, tag: str) -> tuple["Node", ...]:
        return tuple(c for c in self.children if c.tag == tag)

    def child_text(self, *tags: str) -> str:
        node = self.find(*tags)
        return node.text.strip() if node is not None else ""


class _Builder:
    def __init__(self) -> None:
        self.stack: list[tuple[str, dict[str, str], list[str], list[Node]]] = []
        self.root: Node | None = None
        self.nodes = 0
        self.chars = 0

    def start(self, name: str, attrs: dict[str, str]) -> None:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _bad(f"feed has more than {MAX_NODES} elements")
        if len(self.stack) >= MAX_DEPTH:
            raise _bad(f"feed is nested too deep (> {MAX_DEPTH})")
        clean = {_local(k): v for k, v in attrs.items()}
        self.stack.append((_local(name), clean, [], []))

    def end(self, _name: str) -> None:
        tag, attrs, text, children = self.stack.pop()
        node = Node(tag, MappingProxyType(attrs), "".join(text), tuple(children))
        if self.stack:
            self.stack[-1][3].append(node)
        else:
            self.root = node

    def data(self, text: str) -> None:
        self.chars += len(text)
        if self.chars > MAX_TEXT:
            raise _bad("feed text is too large")
        if self.stack:
            self.stack[-1][2].append(text)


def parse_xml(data: bytes) -> Node:
    builder = _Builder()
    parser = expat.ParserCreate(namespace_separator=_NS)
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _forbid_dtd
    parser.EntityDeclHandler = _forbid_dtd
    parser.UnparsedEntityDeclHandler = _forbid_dtd
    parser.ExternalEntityRefHandler = _forbid_external
    parser.StartElementHandler = builder.start
    parser.EndElementHandler = builder.end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        raise _bad(f"feed is not well-formed XML ({expat.ErrorString(exc.code)})") from None
    if builder.root is None:
        raise _bad("feed has no root element")
    return builder.root


def _forbid_dtd(*_args: object) -> None:
    raise _bad("feed declares a DTD or entities; refused (XXE / entity expansion)")


def _forbid_external(*_args: object) -> int:
    raise _bad("feed references an external entity; refused (XXE)")


def _local(name: str) -> str:
    return name.rsplit(_NS, 1)[-1].lower()


def _bad(message: str) -> ResearchError:
    return ResearchError("upstream_error", message)
