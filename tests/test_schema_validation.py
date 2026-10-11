from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from app.core.enums import DeviceStatus, Priority, WorkOrderStatus
from app.schemas.alarm import AlarmCreate
from app.schemas.device import DeviceCreate, DeviceUpdate
from app.schemas.work_order import WorkOrderCreate, WorkOrderUpdate


def _device(**overrides) -> dict:
    data = dict(
        device_code="DEV-001", name="Device", type="compressor", location="Loc", status="normal"
    )
    data.update(overrides)
    return data


@pytest.mark.parametrize(
    "status",
    [DeviceStatus.normal, DeviceStatus.warning, DeviceStatus.fault, "normal", "fault"],
)
def test_device_status_valid_values_pass(status) -> None:
    device = DeviceCreate(**_device(status=status))
    assert device.status in DeviceStatus


@pytest.mark.parametrize("status", ["unknown", "faul", "", "FAULT"])
def test_device_status_invalid_values_raise(status) -> None:
    with pytest.raises(ValidationError):
        DeviceCreate(**_device(status=status))


def test_device_code_too_long_raises() -> None:
    with pytest.raises(ValidationError):
        DeviceCreate(**_device(device_code="X" * 21))


def test_work_order_priority_invalid_raises() -> None:
    with pytest.raises(ValidationError):
        WorkOrderCreate(device_id=1, title="t", priority="urgent")


def test_work_order_status_invalid_raises() -> None:
    with pytest.raises(ValidationError):
        WorkOrderCreate(device_id=1, title="t", status="done")


def test_alarm_severity_invalid_raises() -> None:
    with pytest.raises(ValidationError):
        AlarmCreate(
            device_id=1,
            alarm_code="ALM-1",
            severity="extreme",
            message="m",
            triggered_at=datetime.now(timezone.utc),
        )


def test_work_order_description_too_long_raises() -> None:
    with pytest.raises(ValidationError):
        WorkOrderCreate(device_id=1, title="t", description="x" * 2001)


def test_valid_work_order_and_update() -> None:
    wo = WorkOrderCreate(device_id=1, title="Repair", status="in_progress", priority="high")
    assert wo.status == WorkOrderStatus.in_progress
    assert wo.priority == Priority.high

    upd = WorkOrderUpdate(status="completed", priority=Priority.low)
    assert upd.status == WorkOrderStatus.completed
    assert upd.priority == Priority.low


def test_device_update_enum_optional() -> None:
    upd = DeviceUpdate(status=DeviceStatus.warning)
    assert upd.status == DeviceStatus.warning
    assert DeviceUpdate().status is None
