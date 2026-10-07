import pytest
from datetime import datetime, timezone
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.alarm import Alarm
from app.repositories import device_repo, device_history_repo, alarm_repo, work_order_repo
from app.schemas.device import DeviceCreate
from app.schemas.alarm import AlarmCreate
from app.schemas.work_order import WorkOrderCreate


@pytest.mark.asyncio
async def test_create_and_get_device(db_session: AsyncSession) -> None:
    device_data = DeviceCreate(
        device_code="REPO-001",
        name="Repo Test Device",
        type="compressor",
        location="Test Loc",
        status="normal",
    )
    created = await device_repo.create_device(db_session, device_data)
    assert created.id is not None
    assert created.device_code == "REPO-001"

    found = await device_repo.get_device_by_id(db_session, created.id)
    assert found is not None
    assert found.device_code == "REPO-001"

    found_by_code = await device_repo.get_device_by_code(db_session, "REPO-001")
    assert found_by_code is not None
    assert found_by_code.id == created.id


@pytest.mark.asyncio
async def test_list_devices(db_session: AsyncSession) -> None:
    for i in range(3):
        device_data = DeviceCreate(
            device_code=f"LIST-{i:03d}",
            name=f"List Device {i}",
            type="pump",
            location="Test Loc",
            status="normal",
        )
        await device_repo.create_device(db_session, device_data)

    devices = await device_repo.list_devices(db_session, skip=0, limit=10)
    assert len(devices) >= 3


@pytest.mark.asyncio
async def test_device_history_repo(db_session: AsyncSession) -> None:
    device = Device(device_code="HIST-001", name="History Device", type="motor", location="Loc", status="normal")
    db_session.add(device)
    await db_session.flush()

    now = datetime.now(timezone.utc)
    await device_history_repo.create_history(db_session, device.id, now, 50.0, 2.5, 0.3, "normal")

    histories = await device_history_repo.get_history_by_device(db_session, device.id)
    assert len(histories) == 1
    assert histories[0].temperature == 50.0

    latest = await device_history_repo.get_latest_history(db_session, device.id)
    assert latest is not None


@pytest.mark.asyncio
async def test_alarm_repo(db_session: AsyncSession) -> None:
    device = Device(device_code="ALRM-001", name="Alarm Device", type="valve", location="Loc", status="warning")
    db_session.add(device)
    await db_session.flush()

    alarm_data = AlarmCreate(
        device_id=device.id,
        alarm_code="ALM-P001",
        severity="medium",
        message="Pressure warning",
        triggered_at=datetime.now(timezone.utc),
    )
    created = await alarm_repo.create_alarm(db_session, alarm_data)
    assert created.id is not None

    alarms = await alarm_repo.get_alarms_by_device(db_session, device.id)
    assert len(alarms) == 1
    assert alarms[0].alarm_code == "ALM-P001"


@pytest.mark.asyncio
async def test_work_order_repo(db_session: AsyncSession) -> None:
    device = Device(device_code="WORK-001", name="WO Device", type="sensor", location="Loc", status="fault")
    db_session.add(device)
    await db_session.flush()

    wo_data = WorkOrderCreate(
        device_id=device.id,
        title="Maintenance",
        description="Regular maintenance",
        status="pending",
        priority="medium",
    )
    created = await work_order_repo.create_work_order(db_session, wo_data)
    assert created.id is not None

    work_orders = await work_order_repo.get_work_orders_by_device(db_session, device.id)
    assert len(work_orders) == 1
    assert work_orders[0].title == "Maintenance"
