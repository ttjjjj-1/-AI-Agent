"""R5 的流式旁路：把模型在意图/工具选择时说的话带到 SSE 层。

刻意不进 State、也不改 TraceEvent 负载：
- 进 State 会撞 `TOOL_INPUT_KEYS` 契约与 Day 8 的硬约束；
- 改 TraceEvent 负载会让既有事件契约与测试一起漂移，而本轮只需要"展示给人看"。

默认实现是 Noop：非流式路径（/chat、eval、单测）行为完全不变。
"""

from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import Iterator, Protocol


@dataclass(frozen=True)
class AssistantContent:
    node: str
    content: str


class AssistantContentStore(Protocol):
    def record(self, content: AssistantContent) -> None: ...


class NoopAssistantContent:
    def record(self, content: AssistantContent) -> None:
        return None


class InMemoryAssistantContent:
    """一次请求的旁路收集器；`items` 返回副本。"""

    def __init__(self) -> None:
        self._items: list[AssistantContent] = []

    def record(self, content: AssistantContent) -> None:
        self._items.append(content)

    @property
    def items(self) -> list[AssistantContent]:
        return list(self._items)


NOOP_ASSISTANT_CONTENT = NoopAssistantContent()
_current: ContextVar[AssistantContentStore] = ContextVar(
    "smartops_assistant_content", default=NOOP_ASSISTANT_CONTENT
)


def current_assistant_content() -> AssistantContentStore:
    return _current.get()


def record_assistant_content(node: str, content: str) -> None:
    """空内容不记：没有话可展示时不应产生一个空事件字段。"""
    if isinstance(content, str) and content.strip():
        current_assistant_content().record(AssistantContent(node=node, content=content))


@contextmanager
def use_assistant_content(store: AssistantContentStore) -> Iterator[None]:
    token: Token[AssistantContentStore] = _current.set(store)
    try:
        yield
    finally:
        _current.reset(token)
