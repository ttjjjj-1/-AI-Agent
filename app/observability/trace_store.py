"""可观测性事件契约：纯内存收集器，不 import 数据库/框架。

节点只调用 `record()`；真正的持久化由 API/Service 在请求结束后完成。
`current_trace()` 用 ContextVar 按请求隔离，避免进程级单例图把不同请求的事件混在一起。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Any, Iterator, Protocol


@dataclass(frozen=True)
class TraceEvent:
    """一条可观测性事件。

    字段刻意保持扁平：事件是审计/归因的最小单元，不把 State 或 SDK 对象塞进来。
    `payload` 只放 JSON 安全的小对象（如 purpose/model/source），不放 prompt 原文。
    """

    type: str
    node: str | None = None
    round: int | None = None
    tool: str | None = None
    call_id: str | None = None
    status: str | None = None
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    result_bytes: int | None = None
    payload: dict[str, Any] | None = None


class TraceStore(Protocol):
    def record(self, event: TraceEvent) -> None: ...


class NoopTrace:
    """默认实现：什么都不做。生产/测试未显式注入时不产生任何副作用。"""

    def record(self, event: TraceEvent) -> None:
        return None


class InMemoryTrace:
    """一次 run 的内存收集器；`events` 返回副本，避免调用方改写内部列表。"""

    def __init__(self) -> None:
        self._events: list[TraceEvent] = []

    def record(self, event: TraceEvent) -> None:
        self._events.append(event)

    @property
    def events(self) -> list[TraceEvent]:
        return list(self._events)


NOOP_TRACE = NoopTrace()
_current: ContextVar[TraceStore] = ContextVar("smartops_trace", default=NOOP_TRACE)


def current_trace() -> TraceStore:
    return _current.get()


@contextmanager
def use_trace(store: TraceStore) -> Iterator[None]:
    """把当前请求绑定到一个收集器；退出时恢复上一个值（支持嵌套）。"""
    token: Token[TraceStore] = _current.set(store)
    try:
        yield
    finally:
        _current.reset(token)
