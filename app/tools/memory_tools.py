"""用户长期偏好 Tool（Day 14）。

分层（AGENTS.md §4）：Tool → Service → Repository → Database。本模块不写 SQL、
不 import Repository/ORM 类型、不 import `app.core.database`——落库语义全在
`app.services.memory_service`。

**身份为什么不在参数里**：`user_id` 来自客户端自报、经 `AgentState` 传入，由 executor
的 `_resolve_deps` 按 `ToolSpec.deps` 注入。若把它放进 `params_model`，模型就能在
工具调用参数里写别人的 ID——这是"模型不能伪造身份"的唯一防线（设计 §1.3 / G-13）。

**匿名为什么先判断、后建会话**：`user_id` 为空时 Tool 直接 no-op，连 session 都不开。
顺序反过来会给每个匿名用户的每轮偏好问题白开连接；更糟的是很容易顺着"反正有会话"
演化出一个匿名共享桶，把不同匿名用户的数据混在一起（G-16）。
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import memory_service

# memory_key 列是 String(100)：在参数校验层就拦住超长值，错误才能归因到模型参数，
# 而不是在数据库层变成一个驱动异常。
MEMORY_KEY_MAX_LENGTH = 100


class RememberPreferenceParams(BaseModel):
    """模型可见的只有 key 与 value。

    `extra="forbid"`：模型若试图带 `user_id` 会被当场拒收，而不是被静默忽略后再
    由 deps 注入覆盖——"看起来接受、实际丢弃"会让模型误以为自己切换了用户。
    """

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=MEMORY_KEY_MAX_LENGTH)
    value: dict[str, Any]


class RecallPreferenceParams(BaseModel):
    """`key` 省略表示读取该用户全部偏好；给定时只读一条。"""

    model_config = ConfigDict(extra="forbid")

    key: str | None = Field(default=None, min_length=1, max_length=MEMORY_KEY_MAX_LENGTH)


def _memory_payload(memory: Any) -> dict[str, Any]:
    """ORM → JSON 安全 dict：只挑三个字段，不把带数据库状态的对象漏给 Agent 层。

    `updated_at` 显式转 ISO-8601：Tool 结果会被 `json.dumps` 拼进 observation，
    datetime 直接放进去会抛 TypeError。
    """
    updated_at: datetime | None = memory.updated_at
    return {
        "key": memory.memory_key,
        "value": memory.memory_value,
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
    }


async def remember_preference_tool(
    key: str,
    value: dict[str, Any],
    *,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str | None,
) -> dict[str, Any]:
    """保存当前用户的长期偏好；同名 key 覆盖旧值。"""
    if not user_id:
        return {"stored": False, "reason": "anonymous_user"}

    async with session_factory() as session:
        await memory_service.remember_preference(session, user_id, key, value)
    return {"stored": True, "key": key}


async def recall_preference_tool(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str | None,
    key: str | None = None,
) -> dict[str, Any]:
    """读取当前用户的长期偏好；`key` 为 None 时返回全部。"""
    if not user_id:
        return {"memories": [], "count": 0, "reason": "anonymous_user"}

    async with session_factory() as session:
        memories = await memory_service.recall_preference(session, user_id, key)
    payload = [_memory_payload(memory) for memory in memories]
    return {"memories": payload, "count": len(payload)}
