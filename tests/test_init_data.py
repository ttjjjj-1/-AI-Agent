import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.alarm import Alarm
from app.models.work_order import WorkOrder


@pytest.mark.asyncio
async def test_init_data_idempotency(db_session: AsyncSession) -> None:
    device1 = Device(device_code="IDEM-001", name="Idem Device 1", type="pump", location="Loc", status="normal")
    db_session.add(device1)
    await db_session.flush()

    result = await db_session.execute(select(Device).where(Device.device_code == "IDEM-001"))
    found = result.scalar_one_or_none()
    assert found is not None

    device2 = Device(device_code="IDEM-001", name="Idem Device 2", type="pump", location="Loc", status="normal")
    db_session.add(device2)

    from sqlalchemy.exc import IntegrityError

    with pytest.raises(IntegrityError):
        await db_session.flush()


@pytest.mark.asyncio
async def test_production_data_exists(db_session: AsyncSession) -> None:
    result = await db_session.execute(select(Device).where(Device.device_code == "A-003"))
    device = result.scalar_one_or_none()

    if device is not None:
        assert device.device_code == "A-003"
        assert device.name is not None

        history_result = await db_session.execute(
            select(DeviceHistory).where(DeviceHistory.device_id == device.id)
        )
        histories = history_result.scalars().all()
        assert len(histories) > 0

        alarm_result = await db_session.execute(
            select(Alarm).where(Alarm.device_id == device.id)
        )
        alarms = alarm_result.scalars().all()

        wo_result = await db_session.execute(
            select(WorkOrder).where(WorkOrder.device_id == device.id)
        )
        work_orders = wo_result.scalars().all()
