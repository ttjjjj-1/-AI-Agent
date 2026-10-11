from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import DeviceStatus
from app.models.device_history import DeviceHistory


async def get_history_by_device(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[DeviceHistory]:
    result = await db.execute(
        select(DeviceHistory)
        .where(DeviceHistory.device_id == device_id)
        .order_by(DeviceHistory.timestamp.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_latest_history(db: AsyncSession, device_id: int) -> DeviceHistory | None:
    result = await db.execute(
        select(DeviceHistory)
        .where(DeviceHistory.device_id == device_id)
        .order_by(DeviceHistory.timestamp.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def create_history(
    db: AsyncSession,
    device_id: int,
    timestamp: datetime,
    temperature: float,
    pressure: float,
    vibration: float,
    status: DeviceStatus = DeviceStatus.normal,
) -> DeviceHistory:
    history = DeviceHistory(
        device_id=device_id,
        timestamp=timestamp,
        temperature=temperature,
        pressure=pressure,
        vibration=vibration,
        status=status,
    )
    db.add(history)
    await db.flush()
    await db.refresh(history)
    return history
