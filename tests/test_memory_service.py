from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

# 显式导入模型：测试夹具用 Base.metadata.create_all 建表，
# 不导入就无法把 user_memory 注册进 metadata。
from app.models.user_memory import UserMemory
from app.repositories import user_memory_repo
from app.services import memory_service


@pytest_asyncio.fixture(autouse=True)
async def _clean_user_memory(
    test_schema: None,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[None, None]:
    # test_schema 是 session 级、不逐用例清表；本文件每个用例前清空 user_memory，
    # 避免用例之间的残留行影响 list 计数断言。
    async with test_sessionmaker() as session:
        await session.execute(delete(UserMemory))
        await session.commit()
    yield


@pytest.mark.asyncio
async def test_remember_preference_creates_row_and_commits(
    db_session: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    memory = await memory_service.remember_preference(
        db_session, "user-create", "report_style", {"format": "markdown"}
    )

    assert isinstance(memory, UserMemory)
    assert memory.id is not None
    assert memory.user_id == "user-create"
    assert memory.memory_key == "report_style"
    assert memory.memory_value == {"format": "markdown"}
    assert memory.created_at is not None
    assert memory.updated_at is not None

    # Service 必须已 commit：另一个会话（独立连接）能看到该行。
    async with test_sessionmaker() as other:
        found = await other.get(UserMemory, memory.id)
        assert found is not None
        assert found.memory_value == {"format": "markdown"}


@pytest.mark.asyncio
async def test_remember_preference_upserts_existing_key(db_session: AsyncSession) -> None:
    first = await memory_service.remember_preference(
        db_session, "user-upsert", "theme", {"mode": "dark"}
    )

    # 把 updated_at 改到过去，验证 upsert 是"显式更新 updated_at"，
    # 而不是依赖行没变或模型层 onupdate 的副作用。
    aged = datetime(2020, 1, 1, tzinfo=timezone.utc)
    await db_session.execute(
        update(UserMemory)
        .where(UserMemory.id == first.id)
        .values(updated_at=aged)
    )
    await db_session.commit()

    second = await memory_service.remember_preference(
        db_session, "user-upsert", "theme", {"mode": "light", "language": "zh"}
    )

    assert second.id == first.id
    assert second.created_at == first.created_at
    assert second.memory_value == {"mode": "light", "language": "zh"}
    assert second.updated_at > aged

    memories = await memory_service.recall_preference(db_session, "user-upsert")
    assert len(memories) == 1
    assert memories[0].memory_value == {"mode": "light", "language": "zh"}


@pytest.mark.asyncio
async def test_unique_constraint_rejects_duplicate_user_key(db_session: AsyncSession) -> None:
    db_session.add(
        UserMemory(user_id="user-unique", memory_key="dup", memory_value={"n": 1})
    )
    await db_session.flush()

    db_session.add(
        UserMemory(user_id="user-unique", memory_key="dup", memory_value={"n": 2})
    )
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_recall_preference_isolated_per_user(db_session: AsyncSession) -> None:
    await memory_service.remember_preference(db_session, "user-a", "same_key", {"v": "a"})
    await memory_service.remember_preference(db_session, "user-b", "same_key", {"v": "b"})

    user_a = await memory_service.recall_preference(db_session, "user-a")
    user_b = await memory_service.recall_preference(db_session, "user-b")

    assert len(user_a) == 1
    assert len(user_b) == 1
    assert user_a[0].memory_value == {"v": "a"}
    assert user_b[0].memory_value == {"v": "b"}
    assert user_a[0].id != user_b[0].id


@pytest.mark.asyncio
async def test_recall_preference_by_key_and_all(db_session: AsyncSession) -> None:
    await memory_service.remember_preference(db_session, "user-recall", "alpha", {"n": 1})
    await memory_service.remember_preference(db_session, "user-recall", "beta", {"n": 2})

    by_key = await memory_service.recall_preference(db_session, "user-recall", key="alpha")
    assert len(by_key) == 1
    assert by_key[0].memory_key == "alpha"
    assert by_key[0].memory_value == {"n": 1}

    missing = await memory_service.recall_preference(
        db_session, "user-recall", key="not-exists"
    )
    assert missing == []

    everything = await memory_service.recall_preference(db_session, "user-recall")
    assert {memory.memory_key for memory in everything} == {"alpha", "beta"}


@pytest.mark.asyncio
async def test_empty_user_id_raises_value_error(db_session: AsyncSession) -> None:
    with pytest.raises(ValueError):
        await memory_service.remember_preference(db_session, "", "k", {"v": 1})

    with pytest.raises(ValueError):
        await memory_service.recall_preference(db_session, "", key="k")

    with pytest.raises(ValueError):
        await memory_service.recall_preference(db_session, "")


@pytest.mark.asyncio
async def test_remember_preference_rolls_back_on_error(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_upsert = user_memory_repo.upsert

    async def _upsert_then_boom(
        db: AsyncSession, user_id: str, key: str, value: dict[str, Any]
    ) -> UserMemory:
        # 先真正写入（未 commit），再抛错，确保断言的是 rollback 生效，
        # 而不是"错误发生在任何写入之前"这种假阳性。
        await original_upsert(db, user_id, key, value)
        raise RuntimeError("simulated db failure after write")

    monkeypatch.setattr(user_memory_repo, "upsert", _upsert_then_boom)

    with pytest.raises(RuntimeError):
        await memory_service.remember_preference(db_session, "user-rollback", "k", {"v": 1})

    # rollback 后会话仍可继续工作，且刚才未提交的行已被丢弃。
    monkeypatch.setattr(user_memory_repo, "upsert", original_upsert)
    assert await memory_service.recall_preference(db_session, "user-rollback") == []


@pytest.mark.asyncio
async def test_repository_does_not_commit(
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    async with test_sessionmaker() as writer, test_sessionmaker() as reader:
        stored = await user_memory_repo.upsert(
            writer, "user-nocommit", "k", {"v": 1}
        )
        assert stored.id is not None

        # Repository 只 flush，不 commit；独立连接读不到未提交行。
        assert await user_memory_repo.get(reader, "user-nocommit", "k") is None
        assert await user_memory_repo.list(reader, "user-nocommit") == []

        await writer.rollback()

    async with test_sessionmaker() as verify:
        assert await user_memory_repo.get(verify, "user-nocommit", "k") is None
