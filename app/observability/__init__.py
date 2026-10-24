"""可观测性：事件契约与收集器。

本包不依赖数据库、LLM 或 Agent；节点只向 `TraceStore` 记录事件，持久化在
Service/HTTP 组合根完成。
"""

from app.observability.trace_store import (
    NOOP_TRACE,
    InMemoryTrace,
    NoopTrace,
    TraceEvent,
    TraceStore,
    current_trace,
    use_trace,
)

__all__ = [
    "NOOP_TRACE",
    "InMemoryTrace",
    "NoopTrace",
    "TraceEvent",
    "TraceStore",
    "current_trace",
    "use_trace",
]
