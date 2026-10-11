"""
SmartOps-Agent 模拟数据初始化脚本

生成：
- 30 台设备（A-001 ~ A-030）
- 每台 150 条历史数据
- 合理的告警数据（含重复告警案例）
- 20 个工单

幂等：根据 device_code 判断设备是否已存在，避免重复插入。
"""

import asyncio
import random
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session
from app.core.enums import AlarmSeverity, DeviceStatus, Priority, WorkOrderStatus
from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.alarm import Alarm
from app.models.work_order import WorkOrder

SessionFactory = Callable[[], AsyncSession]

DEVICE_TYPES = ["compressor", "pump", "motor", "valve", "sensor"]
LOCATIONS = ["车间A", "车间B", "车间C", "仓库", "动力站"]

ALARM_CODES = {
    "high_temp": "ALM-T001",
    "high_pressure": "ALM-P001",
    "high_vibration": "ALM-V001",
    "low_pressure": "ALM-P002",
}


def generate_device_code(index: int) -> str:
    return f"A-{index:03d}"


def generate_temperature(base: float, trend: float, noise: float) -> float:
    return base + trend + random.uniform(-noise, noise)


def generate_pressure(base: float, noise: float) -> float:
    return base + random.uniform(-noise, noise)


def generate_vibration(base: float, noise: float) -> float:
    return base + random.uniform(-noise, noise)


async def check_existing_devices(factory: SessionFactory = async_session) -> set[str]:
    async with factory() as session:
        result = await session.execute(select(Device.device_code))
        return set(result.scalars().all())


async def create_devices(existing_codes: set[str], factory: SessionFactory = async_session) -> list[Device]:
    # 确定性保证场景覆盖：至少 3 台 fault、5 台 warning，
    # 避免纯随机导致重复告警/紧急工单等关键场景缺失。
    statuses: list[DeviceStatus] = [DeviceStatus.fault] * 3 + [DeviceStatus.warning] * 5
    statuses += random.choices(
        [DeviceStatus.normal, DeviceStatus.warning], weights=[0.85, 0.15], k=22
    )
    random.shuffle(statuses)

    devices = []
    async with factory() as session:
        for i in range(1, 31):
            code = generate_device_code(i)
            if code in existing_codes:
                continue

            device_type = random.choice(DEVICE_TYPES)
            location = random.choice(LOCATIONS)
            status = statuses[i - 1]

            device = Device(
                device_code=code,
                name=f"{device_type}_{i:03d}",
                type=device_type,
                location=location,
                status=status,
            )
            session.add(device)
            devices.append(device)

        await session.commit()

        for device in devices:
            await session.refresh(device)

    return devices


async def get_all_devices(factory: SessionFactory = async_session) -> list[Device]:
    async with factory() as session:
        result = await session.execute(select(Device))
        return list(result.scalars().all())


async def create_histories(devices: list[Device], factory: SessionFactory = async_session) -> None:
    async with factory() as session:
        now = datetime.now(timezone.utc)

        for device in devices:
            existing = await session.execute(
                select(DeviceHistory).where(DeviceHistory.device_id == device.id).limit(1)
            )
            if existing.scalar_one_or_none():
                continue

            base_temp = (
                45.0
                if device.status == DeviceStatus.normal
                else 65.0
                if device.status == DeviceStatus.warning
                else 85.0
            )
            base_pressure = 2.5
            base_vibration = 0.5

            for j in range(150):
                timestamp = now - timedelta(minutes=150 - j)

                if device.status == DeviceStatus.fault and j > 100:
                    trend = (j - 100) * 0.5
                elif device.status == DeviceStatus.warning and j > 80:
                    trend = (j - 80) * 0.2
                else:
                    trend = 0.0

                temp = generate_temperature(base_temp, trend, 2.0)
                pressure = generate_pressure(base_pressure, 0.3)
                vibration = generate_vibration(base_vibration, 0.1)

                history_status = DeviceStatus.normal
                if temp > 80:
                    history_status = DeviceStatus.fault
                elif temp > 60:
                    history_status = DeviceStatus.warning

                history = DeviceHistory(
                    device_id=device.id,
                    timestamp=timestamp,
                    temperature=round(temp, 2),
                    pressure=round(pressure, 2),
                    vibration=round(vibration, 3),
                    status=history_status,
                )
                session.add(history)

        await session.commit()


async def create_alarms(devices: list[Device], factory: SessionFactory = async_session) -> None:
    async with factory() as session:
        existing = await session.execute(select(Alarm).limit(1))
        if existing.scalar_one_or_none():
            return

        now = datetime.now(timezone.utc)

        for device in devices:
            if device.status in (DeviceStatus.warning, DeviceStatus.fault):
                num_alarms = random.randint(2, 5)

                for k in range(num_alarms):
                    alarm_code = random.choice(list(ALARM_CODES.values()))
                    severity = (
                        AlarmSeverity.high
                        if device.status == DeviceStatus.fault
                        else AlarmSeverity.medium
                    )
                    triggered_at = now - timedelta(hours=random.randint(1, 48))
                    resolved = random.random() > 0.3
                    resolved_at = triggered_at + timedelta(minutes=random.randint(10, 120)) if resolved else None

                    alarm = Alarm(
                        device_id=device.id,
                        alarm_code=alarm_code,
                        severity=severity,
                        message=f"Device {device.device_code} triggered {alarm_code}",
                        triggered_at=triggered_at,
                        resolved_at=resolved_at,
                    )
                    session.add(alarm)

                if device.status == DeviceStatus.fault:
                    for _ in range(3):
                        alarm = Alarm(
                            device_id=device.id,
                            alarm_code=ALARM_CODES["high_temp"],
                            severity=AlarmSeverity.critical,
                            message=f"Device {device.device_code} repeated high temperature alarm",
                            triggered_at=now - timedelta(hours=random.randint(1, 12)),
                            resolved_at=None,
                        )
                        session.add(alarm)

        await session.commit()


async def create_work_orders(devices: list[Device], factory: SessionFactory = async_session) -> None:
    async with factory() as session:
        existing = await session.execute(select(WorkOrder).limit(1))
        if existing.scalar_one_or_none():
            return

        now = datetime.now(timezone.utc)
        fault_devices = [d for d in devices if d.status == DeviceStatus.fault]
        warning_devices = [d for d in devices if d.status == DeviceStatus.warning]

        work_orders_data = []

        for device in fault_devices[:5]:
            work_orders_data.append({
                "device_id": device.id,
                "title": f"紧急维修 {device.name}",
                "description": f"设备 {device.device_code} 发生故障，需要立即维修",
                "status": random.choice([WorkOrderStatus.pending, WorkOrderStatus.in_progress]),
                "priority": Priority.critical,
            })

        for device in warning_devices[:5]:
            work_orders_data.append({
                "device_id": device.id,
                "title": f"预防性维护 {device.name}",
                "description": f"设备 {device.device_code} 状态异常，需要检查",
                "status": random.choice(
                    [WorkOrderStatus.pending, WorkOrderStatus.in_progress, WorkOrderStatus.completed]
                ),
                "priority": Priority.high,
            })

        for device in random.sample(devices, min(10, len(devices))):
            work_orders_data.append({
                "device_id": device.id,
                "title": f"定期保养 {device.name}",
                "description": f"设备 {device.device_code} 定期保养",
                "status": random.choice([WorkOrderStatus.pending, WorkOrderStatus.completed]),
                "priority": random.choice([Priority.low, Priority.medium]),
            })

        for wo_data in work_orders_data[:20]:
            created_at = now - timedelta(days=random.randint(1, 30))
            completed_at = None
            if wo_data["status"] == WorkOrderStatus.completed:
                completed_at = created_at + timedelta(days=random.randint(1, 7))

            work_order = WorkOrder(
                **wo_data,
                created_at=created_at,
                completed_at=completed_at,
            )
            session.add(work_order)

        await session.commit()


async def main(factory: SessionFactory = async_session) -> None:
    print("SmartOps-Agent 模拟数据初始化")
    print("=" * 50)

    existing_codes = await check_existing_devices(factory)
    print(f"已存在设备数: {len(existing_codes)}")

    new_devices = await create_devices(existing_codes, factory)
    print(f"新建设备数: {len(new_devices)}")

    all_devices = await get_all_devices(factory)
    print(f"总设备数: {len(all_devices)}")

    await create_histories(all_devices, factory)
    print("历史数据创建完成")

    await create_alarms(all_devices, factory)
    print("告警数据创建完成")

    await create_work_orders(all_devices, factory)
    print("工单数据创建完成")

    print("=" * 50)
    print("初始化完成")


if __name__ == "__main__":
    asyncio.run(main())
