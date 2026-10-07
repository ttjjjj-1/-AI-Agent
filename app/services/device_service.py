from sqlalchemy.ext.asyncio import AsyncSession

from app.models.device import Device
from app.models.device_history import DeviceHistory
from app.repositories import device_repo, device_history_repo


async def get_device(db: AsyncSession, device_id: int) -> Device | None:
    return await device_repo.get_device_by_id(db, device_id)


async def get_device_by_code(db: AsyncSession, device_code: str) -> Device | None:
    return await device_repo.get_device_by_code(db, device_code)


async def list_devices(db: AsyncSession, skip: int = 0, limit: int = 100) -> list[Device]:
    return await device_repo.list_devices(db, skip=skip, limit=limit)


async def get_device_history(
    db: AsyncSession, device_id: int, skip: int = 0, limit: int = 100
) -> list[DeviceHistory]:
    return await device_history_repo.get_history_by_device(db, device_id, skip=skip, limit=limit)


async def get_latest_device_reading(db: AsyncSession, device_id: int) -> DeviceHistory | None:
    return await device_history_repo.get_latest_history(db, device_id)
