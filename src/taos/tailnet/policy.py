"""Aturan operator web (U3, B60), dipakai dashboard DAN daemon (yang memeriksa ulang dari config
-nya sendiri: dashboard yang disusupi tidak bisa menambah operator)."""

from collections.abc import Sequence

from taos.tailnet.whois import TailnetIdentity


def operator_refusal(
    operators: Sequence[str], nodes: Sequence[str], identity: TailnetIdentity
) -> str | None:
    """Aturan login/node yang juga diperiksa ULANG oleh daemon dari config-nya sendiri."""
    if not operators:
        return "no_operators_configured"
    if identity.login not in operators:
        return "not_operator"
    if nodes and identity.node_id not in nodes:
        return "node_not_allowed"
    return None
