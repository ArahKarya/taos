"""`/memory` di Telegram (F5-1, B29): operator melihat memori dan memutuskan usulan profil."""

from pathlib import Path

from taos.memory.store import (
    AGENT_NOTES,
    OPERATOR_PROFILE,
    MemoryError,
    MemoryStore,
    proposal_check,
)

USAGE = "Usage: /memory · /memory accept <id> · /memory reject <id> · /memory forget <text>"
SHOW_MAX = 3500


def memory_command(state_db: Path, args: list[str]) -> str:
    store = MemoryStore.open(state_db)
    try:
        if not args:
            return _show(store)
        action, rest = args[0].lower(), args[1:]
        if action == "accept" and rest and rest[0].isdigit():
            return _accept(store, int(rest[0]), rest[1] if len(rest) > 1 else None)
        if action == "reject" and len(rest) == 1 and rest[0].isdigit():
            return f"Profile proposal #{rest[0]} rejected: {store.reject(int(rest[0]))}"
        if action == "forget" and rest:
            return f"Removed from the operator profile: {store.remove_profile(' '.join(rest))}"
        return USAGE
    except MemoryError as exc:
        return f"Refused: {exc}"
    finally:
        store.close()


def _accept(store: MemoryStore, proposal_id: int, check: str | None) -> str:
    """Dua langkah: operator melihat teks persisnya, lalu menerima dengan kode cek isi itu
    (review #96, M5: agent bisa menggambarkan usulan berbeda dari yang tersimpan)."""
    if check is None:
        proposal = store.proposal(proposal_id)
        if proposal is None:
            raise MemoryError(f"no pending proposal #{proposal_id}")
        code = proposal_check(proposal.entry)
        return (
            f"Proposal #{proposal_id} will add to your profile exactly:\n{proposal.entry}\n"
            f"To accept, send: /memory accept {proposal_id} {code}"
        )
    return f"Profile proposal #{proposal_id} accepted: {store.accept(proposal_id, check)}"


def _show(store: MemoryStore) -> str:
    """Usulan yang menunggu di depan: pemotongan panjang tidak boleh menyembunyikannya."""
    lines: list[str] = []
    pending = store.pending()
    if pending:
        lines.append("Pending profile proposals (/memory accept <id> or /memory reject <id>):")
        lines += [f"#{p.id} {p.entry}" for p in pending]
    lines.append("Operator profile:")
    lines += [f"- {e}" for e in store.entries(OPERATOR_PROFILE)] or ["(empty)"]
    lines.append("Agent notes:")
    lines += [f"- {e}" for e in store.entries(AGENT_NOTES)] or ["(empty)"]
    text = "\n".join(lines)
    return (
        text
        if len(text) <= SHOW_MAX
        else text[: SHOW_MAX - 20].rsplit("\n", 1)[0] + "\n…(truncated)"
    )
