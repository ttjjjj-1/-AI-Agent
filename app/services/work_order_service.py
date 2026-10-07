from sqlalchemy.ext.asyncio import AsyncSession

from app.models.work_order import WorkOrder
from app.repositories import work_order_repo
from app.schemas.work_order import WorkOrderCreate


async def get_device_work_orders(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[WorkOrder]:
    return await work_order_repo.get_work_orders_by_device(db, device_id, skip=skip, limit=limit)


async def create_work_order(db: AsyncSession, work_order_data: WorkOrderCreate) -> WorkOrder:
    return await work_order_repo.create_work_order(db, work_order_data)
