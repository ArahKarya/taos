"""Diagnostik seleksi walk-forward (F8, B48): kepekaan tetangga grid dan stabilitas pilihan.

Semua angka di sini in-sample (periode train) atau tentang proses seleksi, jadi selalu berlabel
diagnostik dan tidak pernah menjadi kinerja.

- **Tetangga grid**: set yang berbeda tepat satu langkah di satu sumbu grid. Set terpilih yang jauh
  lebih baik dari tetangganya adalah puncak tunggal: kemungkinan besar kebetulan pada data train,
  bukan wilayah parameter yang memang bagus.
- **Stabilitas**: seberapa sering set terpilih berganti antar-jendela. Pilihan yang terus berganti
  berarti seleksi mengejar noise.
"""

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal

from taos.backtest.grid import ParamSet, Variant

__all__ = [
    "SPIKE_RATIO",
    "Neighbour",
    "Robustness",
    "changes",
    "neighbours_of",
    "rank_scores",
    "robustness",
    "unstable",
]

# Puncak tunggal: kurang dari separuh tetangga mencapai 50% skor train set terpilih.
SPIKE_RATIO = Decimal("0.5")


@dataclass(frozen=True)
class Neighbour:
    params: ParamSet
    rank: int | None  # peringkat train di antara set layak; None = tidak layak
    score: Decimal | None


@dataclass(frozen=True)
class Robustness:
    """Peringkat dan skor train set terpilih beserta tetangga grid-nya (DIAGNOSTIK)."""

    rank: int | None
    score: Decimal | None
    neighbours: tuple[Neighbour, ...]

    def lone_spike(self) -> bool:
        # Skor <= 0 (mis. return negatif) tidak punya rasio yang bermakna: tidak dinilai.
        if self.score is None or self.score <= 0 or not self.neighbours:
            return False
        floor = self.score * SPIKE_RATIO
        good = sum(1 for n in self.neighbours if n.score is not None and n.score >= floor)
        return good * 2 < len(self.neighbours)


def rank_scores(scores: Sequence[Decimal | None]) -> list[int | None]:
    """Peringkat skor menurun; seri dimenangkan urutan grid, sama dengan `select_best`."""
    order = sorted(
        (i for i, s in enumerate(scores) if s is not None),
        key=lambda i: (-(scores[i] or Decimal(0)), i),
    )
    ranks: list[int | None] = [None] * len(scores)
    for rank, index in enumerate(order, start=1):
        ranks[index] = rank
    return ranks


def _axis_order(variants: Sequence[Variant]) -> dict[str, list[str]]:
    """Urutan nilai per sumbu sesuai kemunculan pertama (urutan `--grid`)."""
    order: dict[str, list[str]] = {}
    for variant in variants:
        for path, value in variant.params:
            values = order.setdefault(path, [])
            if value not in values:
                values.append(value)
    return order


def neighbours_of(index: int, variants: Sequence[Variant]) -> list[int]:
    """Indeks set yang berbeda tepat satu langkah di tepat satu sumbu dari set `index`."""
    order = _axis_order(variants)
    chosen = dict(variants[index].params)
    found: list[int] = []
    for other, variant in enumerate(variants):
        diff = [(p, v) for p, v in variant.params if chosen.get(p) != v]
        if len(diff) != 1:
            continue
        path, value = diff[0]
        values = order[path]
        if abs(values.index(value) - values.index(chosen[path])) == 1:
            found.append(other)
    return found


def robustness(
    best: int, variants: Sequence[Variant], scores: Sequence[Decimal | None]
) -> Robustness:
    ranks = rank_scores(scores)
    neighbours = tuple(
        Neighbour(variants[i].params, ranks[i], scores[i]) for i in neighbours_of(best, variants)
    )
    return Robustness(ranks[best], scores[best], neighbours)


def changes(chosen: Sequence[ParamSet | None]) -> tuple[int, int]:
    """(pergantian, perbandingan) antar-jendela berurutan yang memilih set; jendela flat atau
    dilewati tidak ikut dibandingkan."""
    picked = [c for c in chosen if c is not None]
    pairs = list(itertools.pairwise(picked))
    return sum(1 for a, b in pairs if a != b), len(pairs)


def unstable(changed: int, transitions: int) -> bool:
    """Lebih dari separuh transisi berganti set: seleksi kemungkinan mengejar noise."""
    return transitions > 0 and changed * 2 > transitions
