from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.schemas.device import DeviceCreate


async def get_device_by_id(db: AsyncSession, device_id: int) -> Device | None:
    result = await db.execute(select(Device).where(Device.id == device_id))
    return result.scalar_one_or_none()


async def get_device_by_code(db: AsyncSession, device_code: str) -> Device | None:
    result = await db.execute(select(Device).where(Device.device_code == device_code))
    return result.scalar_one_or_none()


async def list_devices(db: AsyncSession, skip: int = 0, limit: int = 100) -> list[Device]:
    result = await db.execute(select(Device).offset(skip).limit(limit))
    return list(result.scalars().all())


async def create_device(db: AsyncSession, device_data: DeviceCreate) -> Device:
    device = Device(**device_data.model_dump())
    db.add(device)
    await db.commit()
    await db.refresh(device)
    return device
