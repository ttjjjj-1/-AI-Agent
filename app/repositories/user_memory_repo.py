from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user_memory import UserMemory


async def upsert(
    db: AsyncSession, user_id: str, key: str, value: dict[str, Any]
) -> UserMemory:
    # 用数据库唯一约束做原子 upsert，避免"先查再插"在并发下产生重复行。
    stmt = (
        pg_insert(UserMemory)
        .values(user_id=user_id, memory_key=key, memory_value=value)
        .on_conflict_do_update(
            constraint="uq_user_memory_user_key",
            set_={"memory_value": value, "updated_at": func.now()},
        )
        .returning(UserMemory.id)
    )
    result = await db.execute(stmt)
    memory_id = result.scalar_one()

    # 不能直接 returning(UserMemory)：同一 Session 的身份映射里可能已有该行的旧对象，
    # ORM 会原样返回它，读不到 ON CONFLICT 刚写入的新值。用 populate_existing=True
    # 强制从数据库回读，保证返回对象是更新后的 memory_value / updated_at。
    memory = await db.get(UserMemory, memory_id, populate_existing=True)
    if memory is None:  # pragma: no cover - upsert 刚写入且未删除，理论不可达
        raise RuntimeError("user_memory row disappeared after upsert")
    return memory


async def get(db: AsyncSession, user_id: str, key: str) -> UserMemory | None:
    result = await db.execute(
        select(UserMemory).where(
            UserMemory.user_id == user_id,
            UserMemory.memory_key == key,
        )
    )
    return result.scalar_one_or_none()


async def list(db: AsyncSession, user_id: str) -> list[UserMemory]:
    # 固定按 id 排序：PG 不保证无 ORDER BY 的行序，调用方需要稳定结果。
    result = await db.execute(
        select(UserMemory)
        .where(UserMemory.user_id == user_id)
        .order_by(UserMemory.id)
    )
    return [*result.scalars().all()]
