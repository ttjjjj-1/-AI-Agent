from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import DeviceStatus
from app.models.device import Device
from app.schemas.device import DeviceCreate


async def get_device_by_id(db: AsyncSession, device_id: int) -> Device | None:
    result = await db.execute(select(Device).where(Device.id == device_id))
    return result.scalar_one_or_none()


async def get_device_by_code(db: AsyncSession, device_code: str) -> Device | None:
    result = await db.execute(select(Device).where(Device.device_code == device_code))
    return result.scalar_one_or_none()


async def list_devices(
    db: AsyncSession,
    skip: int = 0,
    limit: int = 100,
    status: DeviceStatus | None = None,
) -> list[Device]:
    stmt = select(Device)
    if status is not None:
        stmt = stmt.where(Device.status == status)
    # 分页必须绑定确定顺序：PG 不保证无 ORDER BY 时的行序，offset 翻页会重复或漏行。
    stmt = stmt.order_by(Device.id).offset(skip).limit(limit)
    result = await db.execute(stmt)
    return list(result.scalars().all())


async def count_devices(db: AsyncSession, status: DeviceStatus | None = None) -> int:
    stmt = select(func.count()).select_from(Device)
    if status is not None:
        stmt = stmt.where(Device.status == status)
    result = await db.execute(stmt)
    return int(result.scalar_one())


async def create_device(db: AsyncSession, device_data: DeviceCreate) -> Device:
    device = Device(**device_data.model_dump())
    db.add(device)
    await db.flush()
    await db.refresh(device)
    return device
