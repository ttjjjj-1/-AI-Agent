from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import WorkOrderStatus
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


async def query_work_orders(
    db: AsyncSession,
    device_id: int,
    *,
    status: WorkOrderStatus | None = None,
    exclude_completed: bool = False,
    skip: int = 0,
    limit: int = 10,
) -> list[WorkOrder]:
    stmt = select(WorkOrder).where(WorkOrder.device_id == device_id)
    if exclude_completed:
        stmt = stmt.where(WorkOrder.status != WorkOrderStatus.completed)
    elif status is not None:
        stmt = stmt.where(WorkOrder.status == status)
    result = await db.execute(
        stmt.order_by(WorkOrder.created_at.desc(), WorkOrder.id.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all())


async def count_active_by_device(db: AsyncSession, device_id: int) -> int:
    stmt = (
        select(func.count())
        .select_from(WorkOrder)
        .where(
            WorkOrder.device_id == device_id,
            WorkOrder.status != WorkOrderStatus.completed,
        )
    )
    result = await db.execute(stmt)
    return int(result.scalar_one())


async def create_work_order(db: AsyncSession, work_order_data: WorkOrderCreate) -> WorkOrder:
    work_order = WorkOrder(**work_order_data.model_dump())
    db.add(work_order)
    await db.flush()
    await db.refresh(work_order)
    return work_order
