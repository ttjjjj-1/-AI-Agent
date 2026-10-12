"""测试播种辅助。

写入后必须 commit：api_client 用 dependency_overrides 提供的是独立连接，
只 flush 未提交的数据对 API 请求不可见。
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AlarmSeverity, DeviceStatus, Priority, WorkOrderStatus
from app.models.alarm import Alarm
from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.work_order import WorkOrder
from app.repositories import alarm_repo, device_history_repo, device_repo, work_order_repo
from app.schemas.alarm import AlarmCreate
from app.schemas.device import DeviceCreate
from app.schemas.work_order import WorkOrderCreate


async def add_device(
    db: AsyncSession, device_code: str, status: DeviceStatus = DeviceStatus.normal
) -> Device:
    device = await device_repo.create_device(
        db,
        DeviceCreate(
            device_code=device_code,
            name=f"device {device_code}",
            type="compressor",
            location="Plant-A",
            status=status,
        ),
    )
    await db.commit()
    return device


async def add_history(
    db: AsyncSession,
    device_id: int,
    *,
    hours_ago: float = 0.0,
    temperature: float = 20.0,
    pressure: float = 1.0,
    vibration: float = 0.1,
    status: DeviceStatus = DeviceStatus.normal,
) -> DeviceHistory:
    timestamp = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    history = await device_history_repo.create_history(
        db, device_id, timestamp, temperature, pressure, vibration, status
    )
    await db.commit()
    return history


async def add_alarm(
    db: AsyncSession,
    device_id: int,
    alarm_code: str,
    *,
    days_ago: float = 0.0,
    severity: AlarmSeverity = AlarmSeverity.high,
) -> Alarm:
    alarm = await alarm_repo.create_alarm(
        db,
        AlarmCreate(
            device_id=device_id,
            alarm_code=alarm_code,
            severity=severity,
            message=f"alarm {alarm_code}",
            triggered_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        ),
    )
    await db.commit()
    return alarm


async def add_work_order(
    db: AsyncSession,
    device_id: int,
    title: str,
    status: WorkOrderStatus = WorkOrderStatus.pending,
    priority: Priority = Priority.medium,
) -> WorkOrder:
    work_order = await work_order_repo.create_work_order(
        db,
        WorkOrderCreate(
            device_id=device_id,
            title=title,
            description=None,
            status=status,
            priority=priority,
        ),
    )
    await db.commit()
    return work_order
