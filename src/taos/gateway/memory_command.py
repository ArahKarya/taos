"""`/memory` di Telegram (F5-1, B29): operator melihat memori dan memutuskan usulan profil."""

from pathlib import Path

from taos.memory.store import AGENT_NOTES, OPERATOR_PROFILE, MemoryError, MemoryStore

USAGE = "Usage: /memory · /memory accept <id> · /memory reject <id> · /memory forget <text>"


def memory_command(state_db: Path, args: list[str]) -> str:
    store = MemoryStore.open(state_db)
    try:
        if not args:
            return _show(store)
        action, rest = args[0].lower(), args[1:]
        if action in {"accept", "reject"} and len(rest) == 1 and rest[0].isdigit():
            decide = store.accept if action == "accept" else store.reject
            entry = decide(int(rest[0]))
            return f"Profile proposal #{rest[0]} {action}ed: {entry}"
        if action == "forget" and rest:
            return f"Removed from the operator profile: {store.remove_profile(' '.join(rest))}"
        return USAGE
    except MemoryError as exc:
        return f"Refused: {exc}"
    finally:
        store.close()


def _show(store: MemoryStore) -> str:
    lines = ["Operator profile:"]
    lines += [f"- {e}" for e in store.entries(OPERATOR_PROFILE)] or ["(empty)"]
    lines.append("Agent notes:")
    lines += [f"- {e}" for e in store.entries(AGENT_NOTES)] or ["(empty)"]
    pending = store.pending()
    if pending:
        lines.append("Pending profile proposals (/memory accept <id> or /memory reject <id>):")
        lines += [f"#{p.id} {p.entry}" for p in pending]
    return "\n".join(lines)
