"""Validasi DAG tugas: kunci unik, dependensi dikenal, tanpa siklus (ditolak saat insert)."""

from collections.abc import Mapping, Sequence


class DagError(ValueError):
    """Graf tugas tidak valid; pesannya aman ditampilkan ke operator."""


def check_dag(edges: Mapping[str, Sequence[str]]) -> tuple[str, ...]:
    """Urutan topologis kunci tugas; `DagError` bila ada dependensi asing, ke diri sendiri, atau
    siklus. `edges[k]` = kunci yang harus selesai sebelum `k`."""
    for key, deps in edges.items():
        unknown = [d for d in deps if d not in edges]
        if unknown:
            raise DagError(f"task {key!r} depends on unknown task(s) {', '.join(unknown)}")
        if key in deps:
            raise DagError(f"task {key!r} depends on itself")
    indegree = {key: len(set(deps)) for key, deps in edges.items()}
    dependents: dict[str, list[str]] = {key: [] for key in edges}
    for key, deps in edges.items():
        for dep in set(deps):
            dependents[dep].append(key)
    ready = sorted(k for k, n in indegree.items() if n == 0)
    order: list[str] = []
    while ready:
        key = ready.pop(0)
        order.append(key)
        for child in sorted(dependents[key]):
            indegree[child] -= 1
            if indegree[child] == 0:
                ready.append(child)
    if len(order) != len(edges):
        stuck = sorted(k for k, n in indegree.items() if n > 0)
        raise DagError(f"dependency cycle among {', '.join(stuck)}")
    return tuple(order)
