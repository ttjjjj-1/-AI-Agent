from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.work_order import WorkOrder
from app.schemas.work_order import WorkOrderCreate


async def get_work_orders_by_device(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[WorkOrder]:
    result = await db.execute(
        select(WorkOrder)
        .where(WorkOrder.device_id == device_id)
        .order_by(WorkOrder.created_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all())


async def create_work_order(db: AsyncSession, work_order_data: WorkOrderCreate) -> WorkOrder:
    work_order = WorkOrder(**work_order_data.model_dump())
    db.add(work_order)
    await db.commit()
    await db.refresh(work_order)
    return work_order
