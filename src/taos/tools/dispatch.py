"""Pipeline dispatch tool (FR-TOOL-04/05, FR-CORE-06).

Urutan: cari tool → cek ketersediaan → validasi argumen → hook pra (fail-closed) → eksekusi
dengan timeout → hook pasca (audit) → amplop tersanitasi. Tidak ada exception yang lolos ke loop.
"""

import contextvars
import logging
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Literal, cast

from jsonschema.exceptions import best_match  # pyright: ignore[reportUnknownVariableType]

from taos.llm.types import ToolCall
from taos.tools.registry import ToolEntry, ToolView
from taos.tools.results import error_result, sanitise, success_result

_log = logging.getLogger("taos.tools")
ResultStatus = Literal["succeeded", "failed", "blocked"]


@dataclass(frozen=True)
class Allow:
    pass


@dataclass(frozen=True)
class Block:
    reason: str


HookDecision = Allow | Block
PreHook = Callable[[ToolCall, ToolEntry], HookDecision]


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    status: ResultStatus
    content: str  # amplop JSON yang dikirim ke model

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"


PostHook = Callable[[ToolCall, ToolEntry, ToolResult], None]


class Dispatcher:
    def __init__(
        self,
        view: ToolView,
        *,
        pre_hooks: Sequence[PreHook] = (),
        post_hooks: Sequence[PostHook] = (),
    ) -> None:
        self._view = view
        self._pre_hooks = tuple(pre_hooks)
        self._post_hooks = tuple(post_hooks)

    def dispatch(self, call: ToolCall) -> ToolResult:
        entry = self._view.get(call.name)
        if entry is None:
            return _failed(call, f"unknown tool {call.name!r}")
        problem = self._precheck(call, entry)
        if problem is not None:
            return problem
        result = self._execute(call, entry)
        self._audit(call, entry, result)
        return result

    def _precheck(self, call: ToolCall, entry: ToolEntry) -> ToolResult | None:
        if call.parse_error is not None:
            return _failed(call, f"invalid arguments: {call.parse_error}")
        if not self._view.is_available(call.name):
            return _failed(call, f"tool {call.name!r} is currently unavailable")
        problem = _schema_problem(entry, call)
        if problem is not None:
            return _failed(call, f"invalid arguments at {problem}")
        for hook in self._pre_hooks:
            decision = _run_pre_hook(hook, call, entry)
            if isinstance(decision, Block):
                return ToolResult(call.id, call.name, "blocked", error_result(decision.reason))
        return None

    def _execute(self, call: ToolCall, entry: ToolEntry) -> ToolResult:
        declared = entry.declared_arguments()
        kwargs = {key: value for key, value in call.arguments.items() if key in declared}
        # Thread terpisah agar timeout bisa ditegakkan; handler yang macet dibiarkan selesai
        # sendiri di latar belakang, hasilnya diabaikan.
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"tool-{entry.name}")
        try:
            # copy_context: handler melihat session_id dan konteks lain milik giliran ini.
            future = executor.submit(contextvars.copy_context().run, entry.handler, **kwargs)
            data = future.result(timeout=entry.timeout_s)
        except FutureTimeout:
            return _failed(call, f"tool {call.name!r} timed out after {entry.timeout_s:g}s")
        except Exception as exc:
            _log.warning("tool %s failed: %s", call.name, sanitise(f"{type(exc).__name__}: {exc}"))
            return _failed(call, f"{type(exc).__name__}: {exc}")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        content = success_result(
            data, untrusted=entry.untrusted_output, max_bytes=entry.max_result_bytes
        )
        return ToolResult(call.id, call.name, "succeeded", content)

    def _audit(self, call: ToolCall, entry: ToolEntry, result: ToolResult) -> None:
        for hook in self._post_hooks:
            try:
                hook(call, entry, result)
            except Exception:
                _log.exception("post-call hook failed for tool %s", call.name)


def _schema_problem(entry: ToolEntry, call: ToolCall) -> str | None:
    """Pesan validasi terbaik (`path: pesan`), atau None jika argumen cocok dengan skema."""
    instance = cast("Any", dict(call.arguments))
    error = best_match(entry.validator.iter_errors(instance))  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if error is None:
        return None
    path = cast("Iterable[object]", error.absolute_path)  # pyright: ignore[reportUnknownMemberType]
    message = cast("str", error.message)  # pyright: ignore[reportUnknownMemberType]
    return f"{'/'.join(str(part) for part in path) or '(root)'}: {message}"


def _run_pre_hook(hook: PreHook, call: ToolCall, entry: ToolEntry) -> HookDecision:
    try:
        return hook(call, entry)
    except Exception as exc:
        _log.warning("pre-call hook failed for tool %s; blocking", call.name)
        return Block(f"blocked: pre-call check failed ({type(exc).__name__})")


def _failed(call: ToolCall, message: str) -> ToolResult:
    return ToolResult(call.id, call.name, "failed", error_result(message))
