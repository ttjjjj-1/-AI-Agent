from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import DeviceStatus
from app.core.exceptions import DeviceCodeNotFoundError, DeviceNotFoundError
from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.repositories import device_history_repo, device_repo
from app.schemas.device import DeviceHealthSummary
from app.services import alarm_service, work_order_service

# "最近 N 天"是业务语义，只在 Service 层定义一次，Repository 只接收算好的 since。
ALARM_LOOKBACK_DAYS = 30


async def get_device(db: AsyncSession, device_id: int) -> Device | None:
    return await device_repo.get_device_by_id(db, device_id)


async def get_device_or_raise(db: AsyncSession, device_id: int) -> Device:
    device = await get_device(db, device_id)
    if device is None:
        raise DeviceNotFoundError(device_id)
    return device


async def get_device_by_code(db: AsyncSession, device_code: str) -> Device | None:
    return await device_repo.get_device_by_code(db, device_code)


async def get_device_by_code_or_raise(db: AsyncSession, device_code: str) -> Device:
    # "查不到就算失败"是业务判断，留在 Service；Repository 仍返回 Optional，
    # Tool 只转结构、不做这个决定。
    device = await get_device_by_code(db, device_code)
    if device is None:
        raise DeviceCodeNotFoundError(device_code)
    return device


async def list_devices(
    db: AsyncSession,
    skip: int = 0,
    limit: int = 100,
    status: DeviceStatus | None = None,
) -> list[Device]:
    return await device_repo.list_devices(db, skip=skip, limit=limit, status=status)


async def count_devices(db: AsyncSession, status: DeviceStatus | None = None) -> int:
    return await device_repo.count_devices(db, status=status)


async def get_device_history(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[DeviceHistory]:
    return await device_history_repo.get_history_by_device(db, device_id, skip=skip, limit=limit)


async def get_latest_device_reading(db: AsyncSession, device_id: int) -> DeviceHistory | None:
    return await device_history_repo.get_latest_history(db, device_id)


async def get_device_health_summary(db: AsyncSession, device_id: int) -> DeviceHealthSummary:
    device = await get_device_or_raise(db, device_id)
    latest = await get_latest_device_reading(db, device_id)
    # 列为 DateTime(timezone=True)，必须用 tz-aware 的 UTC 当前时间做窗口边界，
    # 裸 datetime.now() 是 naive 值，与 aware 列比较会引入时区偏移。
    since = datetime.now(timezone.utc) - timedelta(days=ALARM_LOOKBACK_DAYS)
    recent_alarm_count = await alarm_service.count_alarms_since(db, device_id, since)
    active_work_order_count = await work_order_service.count_active_work_orders(db, device_id)
    return DeviceHealthSummary(
        device_id=device.id,
        status=device.status,
        latest_temperature=latest.temperature if latest else None,
        latest_pressure=latest.pressure if latest else None,
        recent_alarm_count=recent_alarm_count,
        active_work_order_count=active_work_order_count,
    )
