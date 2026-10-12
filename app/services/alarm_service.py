from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.alarm import Alarm
from app.repositories import alarm_repo


async def get_device_alarms(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[Alarm]:
    return await alarm_repo.get_alarms_by_device(db, device_id, skip=skip, limit=limit)


async def count_alarms_since(db: AsyncSession, device_id: int, since: datetime) -> int:
    return await alarm_repo.count_alarms_since(db, device_id, since)
