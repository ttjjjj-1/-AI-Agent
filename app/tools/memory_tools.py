"""用户长期偏好 Tool（Day 14）。

分层（AGENTS.md §4）：Tool → Service → Repository → Database。本模块不写 SQL、
不 import Repository/ORM 类型、不 import `app.core.database`——落库语义全在
`app.services.memory_service`。

**身份为什么不在参数里**：`user_id` 来自客户端自报、经 `AgentState` 传入，由 executor
的 `_resolve_deps` 按 `ToolSpec.deps` 注入。若把它放进 `params_model`，模型就能在
工具调用参数里写别人的 ID——这是"模型不能伪造身份"的唯一防线（设计 §1.3 / G-13）。

**key 为什么不在参数里（Day 14 方案 A）**：真实对照证明模型命名 key 不可靠：
一次写成 `report_style_for_workshop_A`、读成 `report_style`；另一次把"省略 key"
写成字面字符串 `"null"`。所以模型只给 value，服务端生成不透明 key；recall 无参数，
读该用户的全部记忆。模型不再有机会把写入和读取分成两个键空间。

**value 为什么是字符串（Day 14 方案 C）**：模型把偏好压成键值对象时会丢掉原话里的
可执行细节（"先报温度、再报压力"被压成一个看不出顺序的字段）。只存原话，召回后
由系统结构化注入 analysis，语义不在写入端被模型提前解释。
"""

import hashlib
import time
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import memory_service


class RememberPreferenceParams(BaseModel):
    """模型可见参数只有 value（用户原话字符串）；key 由服务端生成。"""

    model_config = ConfigDict(extra="forbid")

    value: str


class RecallPreferenceParams(BaseModel):
    """recall 没有模型可见参数；空模型也保留，方便统一 ToolSpec 契约。"""

    model_config = ConfigDict(extra="forbid")


def _make_memory_key(user_id: str) -> str:
    """服务端生成不透明 key：用户 + 纳秒时间戳的 hash。

    纳秒时间戳让同一用户多次写入各自成行；recall 读全部，不依赖模型记住 key。
    """
    return hashlib.sha256(f"{user_id}:{time.time_ns()}".encode("utf-8")).hexdigest()[:32]


def memory_payload(memory: Any) -> dict[str, Any]:
    """ORM → JSON 安全 dict：只挑三个字段，不把带数据库状态的对象漏给 Agent 层。

    `updated_at` 显式转 ISO-8601：Tool 结果会被 `json.dumps` 拼进 observation，
    datetime 直接放进去会抛 TypeError。turn_start 的自动召回复用同一形状，
    避免 Tool 与 State 两处各写一份映射而漂移。
    """
    updated_at: datetime | None = memory.updated_at
    return {
        "key": memory.memory_key,
        "value": memory.memory_value,
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
    }


async def remember_preference_tool(
    value: str,
    *,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str | None,
) -> dict[str, Any]:
    """保存当前用户的长期偏好（原话字符串）；key 由服务端生成。"""
    if not user_id:
        return {"stored": False, "reason": "anonymous_user"}

    key = _make_memory_key(user_id)
    async with session_factory() as session:
        await memory_service.remember_preference(session, user_id, key, value)
    return {"stored": True, "key": key}


async def recall_preference_tool(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    user_id: str | None,
) -> dict[str, Any]:
    """读取当前用户的全部长期偏好；没有 key 参数。"""
    if not user_id:
        return {"memories": [], "count": 0, "reason": "anonymous_user"}

    async with session_factory() as session:
        memories = await memory_service.recall_preference(session, user_id, None)
    payload = [memory_payload(memory) for memory in memories]
    return {"memories": payload, "count": len(payload)}
