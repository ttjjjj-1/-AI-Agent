"""设备健康摘要的 Service 层语义测试。

这些断言锁的是未来 Agent Tool 依赖的业务定义：30 天告警窗口、
active = status != completed、无读数时为 None 而非 0、返回 Schema 而非 ORM。

全部走 Repository 的 flush-only 写入：db_session 关闭时自动回滚，
不留任何已提交行。init_data 的 create_alarms/create_work_orders 见到
任意已存在行就整体跳过播种，一旦这里 commit 就会污染 test_init_data。
"""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import AlarmSeverity, DeviceStatus, Priority, WorkOrderStatus
from app.core.exceptions import DeviceNotFoundError, NotFoundError
from app.models.alarm import Alarm
from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.work_order import WorkOrder
from app.repositories import (
    alarm_repo,
    device_history_repo,
    device_repo,
    work_order_repo,
)
from app.schemas.alarm import AlarmCreate
from app.schemas.device import DeviceCreate, DeviceHealthSummary
from app.schemas.work_order import WorkOrderCreate
from app.services import alarm_service, device_service, work_order_service


async def _device(db: AsyncSession, code: str, status: DeviceStatus = DeviceStatus.normal) -> Device:
    return await device_repo.create_device(
        db, DeviceCreate(device_code=code, name=code, type="pump", location="L", status=status)
    )


async def _alarm(db: AsyncSession, device_id: int, code: str, days_ago: float = 0.0) -> Alarm:
    return await alarm_repo.create_alarm(
        db,
        AlarmCreate(
            device_id=device_id,
            alarm_code=code,
            severity=AlarmSeverity.high,
            message=code,
            triggered_at=datetime.now(timezone.utc) - timedelta(days=days_ago),
        ),
    )


async def _history(
    db: AsyncSession, device_id: int, hours_ago: float, temperature: float, pressure: float
) -> DeviceHistory:
    return await device_history_repo.create_history(
        db,
        device_id,
        datetime.now(timezone.utc) - timedelta(hours=hours_ago),
        temperature,
        pressure,
        0.1,
        DeviceStatus.normal,
    )


async def _work_order(db: AsyncSession, device_id: int, title: str, status: WorkOrderStatus) -> WorkOrder:
    return await work_order_repo.create_work_order(
        db,
        WorkOrderCreate(
            device_id=device_id,
            title=title,
            description=None,
            status=status,
            priority=Priority.medium,
        ),
    )


async def test_alarm_window_excludes_older_than_30_days(db_session: AsyncSession) -> None:
    device = await _device(db_session, "WIN-001")
    await _alarm(db_session, device.id, "RECENT", days_ago=1)
    await _alarm(db_session, device.id, "STALE", days_ago=31)

    since = datetime.now(timezone.utc) - timedelta(days=30)
    count = await alarm_service.count_alarms_since(db_session, device.id, since)

    assert count == 1


async def test_alarm_window_boundary_is_thirty_days(db_session: AsyncSession) -> None:
    device = await _device(db_session, "WIN-002")
    # 29.9 天在窗口内，30.1 天在窗口外：锁住窗口宽度而不是只锁"排除很久以前"。
    await _alarm(db_session, device.id, "EDGE-IN", days_ago=29.9)
    await _alarm(db_session, device.id, "EDGE-OUT", days_ago=30.1)

    since = datetime.now(timezone.utc) - timedelta(days=30)

    assert await alarm_service.count_alarms_since(db_session, device.id, since) == 1


async def test_alarm_count_is_scoped_to_device(db_session: AsyncSession) -> None:
    target = await _device(db_session, "SCOPE-001")
    other = await _device(db_session, "SCOPE-002")
    await _alarm(db_session, target.id, "T1", days_ago=1)
    await _alarm(db_session, other.id, "O1", days_ago=1)

    since = datetime.now(timezone.utc) - timedelta(days=30)

    assert await alarm_service.count_alarms_since(db_session, target.id, since) == 1
    assert await alarm_service.count_alarms_since(db_session, other.id, since) == 1


async def test_active_work_orders_exclude_completed(db_session: AsyncSession) -> None:
    device = await _device(db_session, "WO-ACT-001")
    await _work_order(db_session, device.id, "pending", WorkOrderStatus.pending)
    await _work_order(db_session, device.id, "in progress", WorkOrderStatus.in_progress)
    await _work_order(db_session, device.id, "done", WorkOrderStatus.completed)

    assert await work_order_service.count_active_work_orders(db_session, device.id) == 2


async def test_active_work_order_count_is_scoped_to_device(db_session: AsyncSession) -> None:
    target = await _device(db_session, "WO-ACT-002")
    other = await _device(db_session, "WO-ACT-003")
    await _work_order(db_session, target.id, "t", WorkOrderStatus.pending)
    await _work_order(db_session, other.id, "o1", WorkOrderStatus.pending)
    await _work_order(db_session, other.id, "o2", WorkOrderStatus.in_progress)

    assert await work_order_service.count_active_work_orders(db_session, target.id) == 1
    assert await work_order_service.count_active_work_orders(db_session, other.id) == 2


async def test_summary_picks_newest_reading(db_session: AsyncSession) -> None:
    device = await _device(db_session, "SUM-001", DeviceStatus.fault)
    await _history(db_session, device.id, hours_ago=2, temperature=10.0, pressure=1.0)
    await _history(db_session, device.id, hours_ago=0, temperature=99.5, pressure=9.25)
    await _history(db_session, device.id, hours_ago=1, temperature=50.0, pressure=5.0)

    summary = await device_service.get_device_health_summary(db_session, device.id)

    assert summary.latest_temperature == 99.5
    assert summary.latest_pressure == 9.25


async def test_summary_reflects_device_status_and_counts(db_session: AsyncSession) -> None:
    device = await _device(db_session, "SUM-002", DeviceStatus.fault)
    await _alarm(db_session, device.id, "A1", days_ago=1)
    await _alarm(db_session, device.id, "A2", days_ago=40)
    await _work_order(db_session, device.id, "open", WorkOrderStatus.pending)
    await _work_order(db_session, device.id, "closed", WorkOrderStatus.completed)

    summary = await device_service.get_device_health_summary(db_session, device.id)

    assert summary.model_dump() == {
        "device_id": device.id,
        "status": DeviceStatus.fault,
        "latest_temperature": None,
        "latest_pressure": None,
        "recent_alarm_count": 1,
        "active_work_order_count": 1,
    }


async def test_summary_returns_schema_not_orm(db_session: AsyncSession) -> None:
    device = await _device(db_session, "SUM-003")
    await _history(db_session, device.id, hours_ago=0, temperature=1.0, pressure=2.0)

    summary = await device_service.get_device_health_summary(db_session, device.id)

    assert isinstance(summary, DeviceHealthSummary)
    assert not isinstance(summary, Device)
    assert summary.device_id == device.id


async def test_summary_without_history_uses_none_not_zero(db_session: AsyncSession) -> None:
    device = await _device(db_session, "SUM-004")

    summary = await device_service.get_device_health_summary(db_session, device.id)

    assert summary.latest_temperature is None
    assert summary.latest_pressure is None
    assert summary.recent_alarm_count == 0
    assert summary.active_work_order_count == 0


async def test_summary_for_unknown_device_raises_not_found(db_session: AsyncSession) -> None:
    with pytest.raises(DeviceNotFoundError) as excinfo:
        await device_service.get_device_health_summary(db_session, 999999)

    assert isinstance(excinfo.value, NotFoundError)
    assert str(excinfo.value) == "Device not found: 999999"


async def test_get_device_or_raise_returns_device_when_present(db_session: AsyncSession) -> None:
    device = await _device(db_session, "GET-001")

    found = await device_service.get_device_or_raise(db_session, device.id)

    assert found.id == device.id
    # 原 get_device 的 Optional 语义保持不变，既有调用方不受影响。
    assert await device_service.get_device(db_session, 999999) is None


async def test_list_devices_is_ordered_by_id(db_session: AsyncSession) -> None:
    created = [await _device(db_session, f"ORD-{i:03d}") for i in range(3)]

    rows = await device_service.list_devices(db_session, skip=0, limit=1000)
    ids = [row.id for row in rows]
    positions = [ids.index(device.id) for device in created]

    assert ids == sorted(ids)
    assert positions == sorted(positions)


async def test_list_devices_pagination_is_disjoint_and_complete(db_session: AsyncSession) -> None:
    created = [await _device(db_session, f"PAGE-{i:03d}") for i in range(5)]
    expected = sorted(device.id for device in created)

    first = await device_service.list_devices(db_session, skip=0, limit=2)
    second = await device_service.list_devices(db_session, skip=2, limit=2)
    third = await device_service.list_devices(db_session, skip=4, limit=2)

    paged = [device.id for device in first + second + third]
    assert len(paged) == len(set(paged))
    assert [i for i in paged if i in expected] == expected


async def test_list_devices_status_filter_matches_count(db_session: AsyncSession) -> None:
    fault = await _device(db_session, "FLT-001", DeviceStatus.fault)
    await _device(db_session, "FLT-002", DeviceStatus.normal)

    rows = await device_service.list_devices(
        db_session, skip=0, limit=1000, status=DeviceStatus.fault
    )
    total = await device_service.count_devices(db_session, DeviceStatus.fault)

    assert all(row.status == DeviceStatus.fault for row in rows)
    assert fault.id in {row.id for row in rows}
    assert total == len(rows)
