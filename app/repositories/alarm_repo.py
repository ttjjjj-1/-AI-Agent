from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.alarm import Alarm
from app.schemas.alarm import AlarmCreate


async def get_alarms_by_device(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[Alarm]:
    result = await db.execute(
        select(Alarm)
        .where(Alarm.device_id == device_id)
        .order_by(Alarm.triggered_at.desc())
        .offset(skip)
        .limit(limit)
    )
    return list(result.scalars().all())


async def create_alarm(db: AsyncSession, alarm_data: AlarmCreate) -> Alarm:
    alarm = Alarm(**alarm_data.model_dump())
    db.add(alarm)
    await db.commit()
    await db.refresh(alarm)
    return alarm
