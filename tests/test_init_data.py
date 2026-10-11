import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.alarm import Alarm
from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.models.work_order import WorkOrder
from scripts import init_data

SEED_CODES = [f"A-{i:03d}" for i in range(1, 31)]


async def _seed_device_ids(session: AsyncSession) -> list[int]:
    result = await session.execute(
        select(Device.id).where(Device.device_code.in_(SEED_CODES))
    )
    return list(result.scalars().all())


async def _count_for(session: AsyncSession, model, device_ids: list[int]) -> int:
    result = await session.execute(
        select(func.count()).select_from(model).where(model.device_id.in_(device_ids))
    )
    return result.scalar_one()


async def _snapshot(factory: async_sessionmaker[AsyncSession]) -> dict[str, int]:
    async with factory() as session:
        ids = await _seed_device_ids(session)
        return {
            "devices": len(ids),
            "histories": await _count_for(session, DeviceHistory, ids),
            "alarms": await _count_for(session, Alarm, ids),
            "work_orders": await _count_for(session, WorkOrder, ids),
        }


async def _clean_seed_tables(factory: async_sessionmaker[AsyncSession]) -> None:
    # 先删子表再删父表，避免外键约束冲突。仅作用于测试库。
    async with factory() as session:
        for table in ("work_orders", "alarms", "device_histories", "devices"):
            await session.execute(text(f"DELETE FROM {table}"))
        await session.commit()


@pytest.mark.asyncio
async def test_seed_devices_cover_a001_to_a030(seeded_db: AsyncSession) -> None:
    result = await seeded_db.execute(
        select(Device.device_code).where(Device.device_code.in_(SEED_CODES))
    )
    assert set(result.scalars().all()) == set(SEED_CODES)


@pytest.mark.asyncio
async def test_seed_history_count_is_4500(seeded_db: AsyncSession) -> None:
    ids = await _seed_device_ids(seeded_db)
    assert await _count_for(seeded_db, DeviceHistory, ids) == 4500


@pytest.mark.asyncio
async def test_seed_has_fault_and_warning_devices(seeded_db: AsyncSession) -> None:
    result = await seeded_db.execute(
        select(Device.status, func.count())
        .where(Device.device_code.in_(SEED_CODES))
        .group_by(Device.status)
    )
    status_counts = dict(result.all())
    assert status_counts.get("fault", 0) >= 3
    assert status_counts.get("warning", 0) >= 5


@pytest.mark.asyncio
async def test_seed_alarms_and_work_orders_linked(seeded_db: AsyncSession) -> None:
    ids = await _seed_device_ids(seeded_db)
    assert await _count_for(seeded_db, Alarm, ids) > 0
    assert await _count_for(seeded_db, WorkOrder, ids) > 0


@pytest.mark.asyncio
async def test_init_is_idempotent(test_schema, test_sessionmaker) -> None:
    await _clean_seed_tables(test_sessionmaker)
    await init_data.main(test_sessionmaker)
    first = await _snapshot(test_sessionmaker)
    await init_data.main(test_sessionmaker)
    second = await _snapshot(test_sessionmaker)

    assert first == second
    assert first["devices"] == 30
    assert first["histories"] == 4500
