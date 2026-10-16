"""设备类 Tool。

分层硬约束（AGENTS.md §4）：Tool → Service → Repository → Database。
本模块不得出现 SQL 语句、直接的语句执行或 ORM 对象：取数据一律经 Service。
"""

from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.schemas.device import DeviceResponse
from app.services import device_service


class DeviceIdParams(BaseModel):
    """工具入参契约，用于校验**模型给出的**参数（不是 Python 调用方的）。

    Python 侧调用仍然不做入参校验——那是 Day 5 定下的边界：device_id=0 要走到
    Service 抛 DeviceNotFoundError。这里加约束只作用于 LLM Tool Calling 那条路径，
    让明显非法的参数在进数据库之前就被拦下并回喂给模型纠正。
    """

    device_id: int = Field(ge=1)


class DeviceCodeParams(BaseModel):
    device_code: str = Field(min_length=1, max_length=20)


async def get_device_health_summary_tool(
    device_id: int,
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """查询设备健康摘要，返回 JSON 安全的 dict。

    session_factory 必填、不给默认值：默认指向全局工厂会让忘记注入的调用静默读写
    开发库，而测试照样全绿。

    返回 dict 而不是 Schema 或 ORM 实例：observation 要被拼进 Prompt，必须可直接
    序列化；同时避免把带数据库状态的 ORM 对象泄漏给 Agent 层。
    """
    async with session_factory() as session:
        summary = await device_service.get_device_health_summary(session, device_id)
    return summary.model_dump(mode="json")


async def get_device_by_code_tool(
    device_code: str,
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """按设备编号定位设备，返回数字 id 与基本信息。

    有了它，"A-007 怎么样" 才能被拆成两步：先 code→id，再取健康摘要。
    "查不到"的行为由 Service 决定（抛 DeviceCodeNotFoundError），Tool 只转结构。
    """
    async with session_factory() as session:
        device = await device_service.get_device_by_code_or_raise(session, device_code)
    return DeviceResponse.model_validate(device).model_dump(mode="json")


async def get_device_profile_tool(
    device_id: int,
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """按数字设备 ID 取设备档案（编号、名称、类型、位置、状态、建档与更新时间）。

    为什么单独有这一条：档案字段过去**只有** `get_device_by_code` 会返回，而它只认编号。
    于是"设备 7 在哪个车间"没有正规路径——Day 8 第三轮里模型是靠把 7 猜成 `A-007` 答对的，
    那是巧合不是能力（编号形状是数据约定）。缺的是 by-id 的档案入口，不是更聪明的猜法。

    与 `get_device_by_code_tool` 返回同一个 Schema：两份形状各自漂移迟早不一致。
    """
    async with session_factory() as session:
        device = await device_service.get_device_or_raise(session, device_id)
    return DeviceResponse.model_validate(device).model_dump(mode="json")
