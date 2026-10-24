"""可观测性查询端点的响应契约（Day 15 Stage 2 C 线）。

只做 Pydantic 表达：run 元数据与事件流一一对应 `agent_runs` / `agent_events`，
事件字段与 `TraceEvent` 保持同名同义，查询端点不需要二次改名。
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class AgentRunSummary(BaseModel):
    """列表项：一次 run 的元数据，不含事件流。"""

    model_config = ConfigDict(from_attributes=True)

    run_id: str
    thread_id: str
    status: str
    started_at: datetime
    ended_at: datetime | None
    final_answer: str | None
    # 只给计数与截断摘录：列表页不搬运完整错误文本，详情看 events / 日志。
    errors_count: int
    errors_excerpt: str | None
    tool_round: int


class AgentEventResponse(BaseModel):
    """一条有序事件；字段与 `app.observability.trace_store.TraceEvent` 对齐。"""

    model_config = ConfigDict(from_attributes=True)

    seq: int
    type: str
    node: str | None
    round: int | None
    tool: str | None
    call_id: str | None
    status: str | None
    latency_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    finish_reason: str | None
    result_bytes: int | None
    payload: dict[str, Any] | None
    created_at: datetime


class AgentRunDetail(AgentRunSummary):
    """详情：run 元数据 + 按 seq 升序的事件流。"""

    events: list[AgentEventResponse]


class AgentRunListResponse(BaseModel):
    items: list[AgentRunSummary]
    total: int
    page: int
    page_size: int
