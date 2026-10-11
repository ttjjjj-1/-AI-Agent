import pytest
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError

from app.repositories import device_repo, device_history_repo, alarm_repo
from app.schemas.alarm import AlarmCreate
from app.schemas.device import DeviceCreate
from app.schemas.work_order import WorkOrderCreate
from app.services import work_order_service


@pytest.mark.asyncio
async def test_repository_flush_does_not_commit(test_schema, test_sessionmaker) -> None:
    async with test_sessionmaker() as s1:
        created = await device_repo.create_device(
            s1,
            DeviceCreate(
                device_code="TX-001",
                name="TX Device",
                type="compressor",
                location="Loc",
                status="normal",
            ),
        )
        assert created.id is not None  # flush 后 id 立即可访问

        async with test_sessionmaker() as s2:
            found = await device_repo.get_device_by_code(s2, "TX-001")
            assert found is None  # 未提交，独立会话不可见


@pytest.mark.asyncio
async def test_service_commits(test_schema, test_sessionmaker) -> None:
    async with test_sessionmaker() as s:
        device = await device_repo.create_device(
            s,
            DeviceCreate(
                device_code="TX-DEV-001",
                name="Dev",
                type="pump",
                location="Loc",
                status="normal",
            ),
        )
        await s.commit()
        device_id = device.id

    async with test_sessionmaker() as s1:
        await work_order_service.create_work_order(
            s1,
            WorkOrderCreate(
                device_id=device_id,
                title="TX WO",
                description=None,
                status="pending",
                priority="medium",
            ),
        )

    async with test_sessionmaker() as s2:
        work_orders = await work_order_service.get_device_work_orders(s2, device_id)
        assert len(work_orders) == 1  # service 已 commit，独立会话可见


@pytest.mark.asyncio
async def test_multi_repo_atomic_commit(test_schema, test_sessionmaker) -> None:
    async with test_sessionmaker() as s:
        device = await device_repo.create_device(
            s,
            DeviceCreate(
                device_code="TX-ATOM-001",
                name="A",
                type="motor",
                location="Loc",
                status="normal",
            ),
        )
        await device_history_repo.create_history(
            s, device.id, datetime.now(timezone.utc), 50.0, 2.5, 0.3, "normal"
        )
        await alarm_repo.create_alarm(
            s,
            AlarmCreate(
                device_id=device.id,
                alarm_code="ALM-X",
                severity="low",
                message="m",
                triggered_at=datetime.now(timezone.utc),
            ),
        )
        await s.commit()  # 多个 repo flush + 单次 commit → 原子
        device_id = device.id

    async with test_sessionmaker() as s2:
        histories = await device_history_repo.get_history_by_device(s2, device_id)
        alarms = await alarm_repo.get_alarms_by_device(s2, device_id)
        assert len(histories) == 1
        assert len(alarms) == 1


@pytest.mark.asyncio
async def test_multi_repo_atomic_rollback_on_failure(test_schema, test_sessionmaker) -> None:
    # 模拟服务层事务：先写设备（flush），再写一条外键非法的告警触发失败，
    # 异常时回滚 → 前一个设备写入不得被提交。
    async with test_sessionmaker() as s:
        await device_repo.create_device(
            s,
            DeviceCreate(
                device_code="TX-FAIL-001",
                name="A",
                type="motor",
                location="Loc",
                status="normal",
            ),
        )
        try:
            await alarm_repo.create_alarm(
                s,
                AlarmCreate(
                    device_id=999999,
                    alarm_code="ALM-X",
                    severity="low",
                    message="m",
                    triggered_at=datetime.now(timezone.utc),
                ),
            )
            await s.commit()
        except IntegrityError:
            await s.rollback()

    async with test_sessionmaker() as s2:
        found = await device_repo.get_device_by_code(s2, "TX-FAIL-001")
        assert found is None  # 前一个写入随回滚丢弃，未提交
