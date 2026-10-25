"""WorkOrder 只读 Tool：按设备查询工单明细，不创建、修改或关闭工单。"""

from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services import device_service, work_order_service

WorkOrderQueryStatus = Literal["pending", "in_progress", "completed", "unfinished"]


class QueryWorkOrderParams(BaseModel):
    device_id: int = Field(ge=1)
    status: WorkOrderQueryStatus | None = None
    limit: int = Field(default=10, ge=1, le=50)


def _work_order_payload(order: Any) -> dict[str, Any]:
    # 描述最长 2000 字；只回传前 200 字，避免十条工单撑爆提示词。
    description = order.description[:200] if order.description is not None else None
    return {
        "id": order.id,
        "device_id": order.device_id,
        "title": order.title,
        "description": description,
        "status": order.status.value,
        "priority": order.priority.value,
        "created_at": order.created_at.isoformat(),
        "completed_at": order.completed_at.isoformat() if order.completed_at else None,
    }


async def query_work_order(
    device_id: int,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    status: WorkOrderQueryStatus | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """返回 {"items", "returned", "has_more"}；设备不存在时抛 DeviceNotFoundError。"""
    async with session_factory() as session:
        await device_service.get_device_or_raise(session, device_id)
        orders, has_more = await work_order_service.query_work_orders(
            session, device_id, status=status, limit=limit
        )
    items = [_work_order_payload(order) for order in orders]
    return {"items": items, "returned": len(items), "has_more": has_more}
