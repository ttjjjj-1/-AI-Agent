import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.alarm import Alarm
from app.models.work_order import WorkOrder


@pytest.mark.asyncio
async def test_device_creation(db_session: AsyncSession) -> None:
    device = Device(
        device_code="TEST-001",
        name="Test Device",
        type="compressor",
        location="Test Location",
        status="normal",
    )
    db_session.add(device)
    await db_session.flush()

    result = await db_session.execute(select(Device).where(Device.device_code == "TEST-001"))
    found = result.scalar_one_or_none()
    assert found is not None
    assert found.name == "Test Device"
    assert found.type == "compressor"


@pytest.mark.asyncio
async def test_device_code_unique_constraint(db_session: AsyncSession) -> None:
    from sqlalchemy.exc import IntegrityError

    device1 = Device(device_code="UNIQUE-001", name="Device 1", type="pump", location="Loc A", status="normal")
    device2 = Device(device_code="UNIQUE-001", name="Device 2", type="pump", location="Loc B", status="normal")

    db_session.add(device1)
    await db_session.flush()

    db_session.add(device2)
    with pytest.raises(IntegrityError):
        await db_session.flush()


@pytest.mark.asyncio
async def test_device_history_relationship(db_session: AsyncSession) -> None:
    device = Device(device_code="REL-001", name="Rel Device", type="motor", location="Loc C", status="normal")
    db_session.add(device)
    await db_session.flush()

    from datetime import datetime, timezone
    from sqlalchemy.orm import selectinload

    history = DeviceHistory(
        device_id=device.id,
        timestamp=datetime.now(timezone.utc),
        temperature=50.0,
        pressure=2.5,
        vibration=0.3,
        status="normal",
    )
    db_session.add(history)
    await db_session.flush()

    result = await db_session.execute(
        select(Device).options(selectinload(Device.histories)).where(Device.id == device.id)
    )
    loaded = result.scalar_one()
    assert len(loaded.histories) == 1
    assert loaded.histories[0].temperature == 50.0


@pytest.mark.asyncio
async def test_alarm_creation(db_session: AsyncSession) -> None:
    device = Device(device_code="ALM-001", name="Alarm Device", type="valve", location="Loc D", status="warning")
    db_session.add(device)
    await db_session.flush()

    from datetime import datetime, timezone

    alarm = Alarm(
        device_id=device.id,
        alarm_code="ALM-T001",
        severity="high",
        message="High temperature",
        triggered_at=datetime.now(timezone.utc),
    )
    db_session.add(alarm)
    await db_session.flush()

    result = await db_session.execute(select(Alarm).where(Alarm.device_id == device.id))
    alarms = result.scalars().all()
    assert len(alarms) == 1
    assert alarms[0].alarm_code == "ALM-T001"


@pytest.mark.asyncio
async def test_work_order_creation(db_session: AsyncSession) -> None:
    device = Device(device_code="WO-001", name="WO Device", type="sensor", location="Loc E", status="fault")
    db_session.add(device)
    await db_session.flush()

    work_order = WorkOrder(
        device_id=device.id,
        title="Repair needed",
        description="Device requires maintenance",
        status="pending",
        priority="high",
    )
    db_session.add(work_order)
    await db_session.flush()

    result = await db_session.execute(select(WorkOrder).where(WorkOrder.device_id == device.id))
    work_orders = result.scalars().all()
    assert len(work_orders) == 1
    assert work_orders[0].title == "Repair needed"
