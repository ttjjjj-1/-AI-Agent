"""设备类 Tool。

分层硬约束（AGENTS.md §4）：Tool → Service → Repository → Database。
本模块不得出现 SQL 语句、直接的语句执行或 ORM 对象：取数据一律经 Service。
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import device_service


async def get_device_health_summary_tool(
    device_id: int,
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """查询设备健康摘要，返回 JSON 安全的 dict。

    session_factory 必填、不给默认值：默认指向全局工厂会让忘记注入的调用静默读写
    开发库，而测试照样全绿。

    返回 dict 而不是 Schema 或 ORM 实例：observation 要被拼进 Prompt，必须可直接
    序列化；同时避免把带数据库状态的 ORM 对象泄漏给 Agent 层。

    Tool 不做入参校验：设备不存在由 Service 抛 DeviceNotFoundError，调用方按异常
    分支处理。这里预校验只会多拦一次 SELECT，并把同一件事变成两种错误类型。
    """
    async with session_factory() as session:
        summary = await device_service.get_device_health_summary(session, device_id)
    return summary.model_dump(mode="json")
