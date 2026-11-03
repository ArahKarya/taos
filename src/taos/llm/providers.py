"""Profil provider: data deklaratif tentang di mana dan bagaimana model dipanggil (P3)."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal

Wire = Literal["anthropic_messages", "openai_chat"]
DEFAULT_CONTEXT_WINDOW = 200_000


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    wire: Wire
    base_url: str
    secret_name: str
    default_model: str
    context_windows: Mapping[str, int] = field(default_factory=dict[str, int])

    def __post_init__(self) -> None:
        object.__setattr__(self, "context_windows", MappingProxyType(dict(self.context_windows)))

    def context_window(self, model: str) -> int:
        return self.context_windows.get(model, DEFAULT_CONTEXT_WINDOW)


BUILTIN_PROVIDERS: Mapping[str, ProviderProfile] = MappingProxyType(
    {
        "anthropic": ProviderProfile(
            name="anthropic",
            wire="anthropic_messages",
            base_url="https://api.anthropic.com",
            secret_name="ANTHROPIC_API_KEY",  # noqa: S106 - nama kunci, bukan nilainya
            default_model="claude-sonnet-5-5",
        ),
        "openai_compat": ProviderProfile(
            name="openai_compat",
            wire="openai_chat",
            base_url="https://api.openai.com",
            secret_name="OPENAI_API_KEY",  # noqa: S106 - nama kunci, bukan nilainya
            default_model="gpt-4o-mini",
        ),
    }
)


def get_provider(name: str) -> ProviderProfile:
    try:
        return BUILTIN_PROVIDERS[name]
    except KeyError:
        raise KeyError(f"unknown provider {name!r}; known: {sorted(BUILTIN_PROVIDERS)}") from None
