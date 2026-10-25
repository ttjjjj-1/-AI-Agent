from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import WorkOrderStatus
from app.models.work_order import WorkOrder
from app.repositories import work_order_repo
from app.schemas.work_order import WorkOrderCreate


async def get_device_work_orders(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[WorkOrder]:
    return await work_order_repo.get_work_orders_by_device(db, device_id, skip=skip, limit=limit)


async def query_work_orders(
    db: AsyncSession,
    device_id: int,
    *,
    status: str | None = None,
    limit: int = 10,
) -> tuple[list[WorkOrder], bool]:
    """返回 (本页工单, 是否还有更多)；unfinished 与 active_work_order_count 同口径。"""
    fetch_limit = limit + 1
    if status is None:
        rows = await work_order_repo.query_work_orders(
            db, device_id, limit=fetch_limit
        )
    elif status == "unfinished":
        rows = await work_order_repo.query_work_orders(
            db, device_id, exclude_completed=True, limit=fetch_limit
        )
    else:
        rows = await work_order_repo.query_work_orders(
            db,
            device_id,
            status=WorkOrderStatus(status),
            limit=fetch_limit,
        )
    return rows[:limit], len(rows) > limit


async def count_active_work_orders(db: AsyncSession, device_id: int) -> int:
    return await work_order_repo.count_active_by_device(db, device_id)


async def create_work_order(db: AsyncSession, work_order_data: WorkOrderCreate) -> WorkOrder:
    # 事务边界在 Service：repo 只 flush，此处统一 commit/rollback。
    try:
        work_order = await work_order_repo.create_work_order(db, work_order_data)
        await db.commit()
        return work_order
    except Exception:
        await db.rollback()
        raise
