"""模拟控制 Tool：让"工具级风险闸门"第一次有一个可真正执行的注册条目。

它只读取设备档案来证明目标是真设备；不写库、不下发指令、不出网。真实设备的
控制逻辑不在 Phase 8 范围内，这个工具明确是 clearly-labeled mock（AGENTS.md §13）。
"""

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import device_service


class SimulatedControlParams(BaseModel):
    device_id: int = Field(ge=1)
    action: Literal["start", "stop"]


async def simulated_device_control_tool(
    device_id: int,
    action: Literal["start", "stop"],
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """模拟启停：只查设备档案，返回可审计的演练结果，不触碰真实设备。"""
    async with session_factory() as session:
        device = await device_service.get_device_or_raise(session, device_id)
    return {
        "simulated": True,
        "dispatched_to_device": False,
        "device_id": device.id,
        "device_code": device.device_code,
        "device_name": device.name,
        "action": action,
        "note": "这是模拟操作：未向任何真实设备下发指令，结果仅用于验证人工确认链路。",
    }
