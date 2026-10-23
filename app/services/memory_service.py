from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_memory import UserMemory
from app.repositories import user_memory_repo


def _require_user_id(user_id: str) -> None:
    # 匿名 no-op 由 Tool 层先行处理；能走到 Service 的空 user_id 属于调用方错误。
    if not user_id:
        raise ValueError("user_id must not be empty")


async def remember_preference(
    db: AsyncSession, user_id: str, key: str, value: dict[str, Any]
) -> UserMemory:
    _require_user_id(user_id)
    try:
        memory = await user_memory_repo.upsert(db, user_id, key, value)
        await db.commit()
        return memory
    except Exception:
        await db.rollback()
        raise


async def recall_preference(
    db: AsyncSession, user_id: str, key: str | None = None
) -> list[UserMemory]:
    _require_user_id(user_id)
    if key is None:
        return await user_memory_repo.list(db, user_id)
    memory = await user_memory_repo.get(db, user_id, key)
    return [memory] if memory is not None else []
