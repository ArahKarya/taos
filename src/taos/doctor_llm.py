"""`taos doctor --live`: endpoint LLM (F4-2, B25).

Memeriksa endpoint `/v1/models` provider (9router di Pi untuk `openai_compat`), kunci diterima,
model utama/pembantu/cadangan ditawarkan, dan setiap model punya harga (R17 menolak pemakaian
tanpa harga di luar paper). Kunci tidak pernah masuk ke pesan.
"""

import httpx

from taos.config.profile import ProfilePaths
from taos.config.schema import TaosConfig
from taos.config.secrets import SecretsError, load_secrets
from taos.doctor_types import CheckResult
from taos.llm.providers import get_provider

TIMEOUT_S = 5
NAME = "llm_live"


def check_llm_live(paths: ProfilePaths, config: TaosConfig, http: httpx.Client) -> CheckResult:
    llm = config.llm
    provider = get_provider(llm.provider)
    try:
        key = load_secrets(paths.env).get(provider.secret_name)
    except (SecretsError, KeyError):
        return CheckResult(NAME, "warn", f"skipped: {provider.secret_name} is not set")
    base = (llm.base_url or provider.base_url).rstrip("/")
    try:
        offered = _models(http, base, provider.name, key)
    except _LlmCheckError as exc:
        return CheckResult(NAME, "fail", str(exc), f"check llm.base_url and the key in {paths.env}")
    return _verdict(config, offered, base)


class _LlmCheckError(Exception):
    pass


def _models(http: httpx.Client, base: str, provider: str, key: str) -> frozenset[str]:
    headers = (
        {"x-api-key": key, "anthropic-version": "2023-06-01"}
        if provider == "anthropic"
        else {"Authorization": f"Bearer {key}"}
    )
    try:
        response = http.get(f"{base}/v1/models", headers=headers, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise _LlmCheckError(f"{base} unreachable ({type(exc).__name__})") from None
    if response.status_code in {401, 403}:
        raise _LlmCheckError(f"{base} rejected the key (HTTP {response.status_code})")
    if response.status_code != 200:
        raise _LlmCheckError(f"{base} answered HTTP {response.status_code}")
    try:
        rows = response.json().get("data", [])
    except (ValueError, AttributeError):
        raise _LlmCheckError(f"{base} returned an unreadable model list") from None
    return frozenset(str(r.get("id")) for r in rows if isinstance(r, dict))  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType, reportUnknownVariableType]


def _verdict(config: TaosConfig, offered: frozenset[str], base: str) -> CheckResult:
    llm = config.llm
    used = {llm.model, *llm.aux.values()}
    if llm.fallback is not None and llm.fallback.provider == llm.provider:
        used.add(llm.fallback.model)
    problems: list[str] = []
    missing = sorted(used - offered)
    if missing:
        problems.append(f"not offered: {', '.join(missing)}")
    unpriced = sorted(used - set(llm.pricing))
    if unpriced and config.mode != "paper":
        problems.append(f"no price: {', '.join(unpriced)} (R17 blocks entries)")
    if problems:
        return CheckResult(NAME, "fail", "; ".join(problems), "edit llm in config.yaml")
    return CheckResult(NAME, "ok", f"{base}: {', '.join(sorted(used))} offered and priced")
