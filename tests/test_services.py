import pytest
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.services import device_service, alarm_service, work_order_service
from app.schemas.work_order import WorkOrderCreate


@pytest.mark.asyncio
async def test_device_service_get_device(db_session: AsyncSession) -> None:
    device = Device(device_code="SVC-001", name="Service Device", type="compressor", location="Loc", status="normal")
    db_session.add(device)
    await db_session.flush()

    found = await device_service.get_device(db_session, device.id)
    assert found is not None
    assert found.device_code == "SVC-001"


@pytest.mark.asyncio
async def test_device_service_get_by_code(db_session: AsyncSession) -> None:
    device = Device(device_code="SVC-002", name="Service Device 2", type="pump", location="Loc", status="normal")
    db_session.add(device)
    await db_session.flush()

    found = await device_service.get_device_by_code(db_session, "SVC-002")
    assert found is not None
    assert found.name == "Service Device 2"


@pytest.mark.asyncio
async def test_device_service_list_devices(db_session: AsyncSession) -> None:
    for i in range(2):
        device = Device(device_code=f"SVCL-{i:03d}", name=f"List {i}", type="motor", location="Loc", status="normal")
        db_session.add(device)
    await db_session.flush()

    devices = await device_service.list_devices(db_session, skip=0, limit=10)
    assert len(devices) >= 2


@pytest.mark.asyncio
async def test_device_service_get_history(db_session: AsyncSession) -> None:
    device = Device(device_code="SVCH-001", name="History Device", type="valve", location="Loc", status="normal")
    db_session.add(device)
    await db_session.flush()

    from app.repositories import device_history_repo

    now = datetime.now(timezone.utc)
    await device_history_repo.create_history(db_session, device.id, now, 55.0, 2.3, 0.4, "normal")

    histories = await device_service.get_device_history(db_session, device.id)
    assert len(histories) == 1

    latest = await device_service.get_latest_device_reading(db_session, device.id)
    assert latest is not None
    assert latest.temperature == 55.0


@pytest.mark.asyncio
async def test_alarm_service_get_alarms(db_session: AsyncSession) -> None:
    device = Device(device_code="SVCA-001", name="Alarm Device", type="sensor", location="Loc", status="warning")
    db_session.add(device)
    await db_session.flush()

    from app.repositories import alarm_repo
    from app.schemas.alarm import AlarmCreate

    alarm_data = AlarmCreate(
        device_id=device.id,
        alarm_code="ALM-V001",
        severity="low",
        message="Vibration alert",
        triggered_at=datetime.now(timezone.utc),
    )
    await alarm_repo.create_alarm(db_session, alarm_data)

    alarms = await alarm_service.get_device_alarms(db_session, device.id)
    assert len(alarms) == 1
    assert alarms[0].alarm_code == "ALM-V001"


@pytest.mark.asyncio
async def test_work_order_service_create_and_get(db_session: AsyncSession) -> None:
    device = Device(device_code="SVCW-001", name="WO Device", type="compressor", location="Loc", status="fault")
    db_session.add(device)
    await db_session.flush()

    wo_data = WorkOrderCreate(
        device_id=device.id,
        title="Emergency Repair",
        description="Device failure",
        status="pending",
        priority="critical",
    )
    created = await work_order_service.create_work_order(db_session, wo_data)
    assert created.id is not None

    work_orders = await work_order_service.get_device_work_orders(db_session, device.id)
    assert len(work_orders) == 1
    assert work_orders[0].title == "Emergency Repair"


@pytest.mark.asyncio
async def test_work_order_service_rolls_back_on_error(db_session: AsyncSession) -> None:
    from sqlalchemy.exc import IntegrityError

    wo_data = WorkOrderCreate(
        device_id=999999,
        title="Bad WO",
        description=None,
        status="pending",
        priority="medium",
    )
    with pytest.raises(IntegrityError):
        await work_order_service.create_work_order(db_session, wo_data)

    # 回滚后会话仍可用，且无残留数据
    work_orders = await work_order_service.get_device_work_orders(db_session, 999999)
    assert work_orders == []
