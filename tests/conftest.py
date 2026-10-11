from collections.abc import AsyncGenerator

import pytest_asyncio
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import Base
from app.models import Device, DeviceHistory, Alarm, WorkOrder
from scripts import init_data
from scripts.ensure_test_db import ensure_test_db
from tests._db_guard import assert_safe_test_database

settings = get_settings()
# 纯逻辑护栏：不连接数据库，导入 conftest 即校验配置安全，失败则直接抛异常。
assert_safe_test_database(settings.database_url, settings.test_database_url)


@pytest_asyncio.fixture(scope="session")
async def test_engine() -> AsyncGenerator[AsyncEngine, None]:
    # 护栏通过后、创建 Engine 之前，先确保测试库存在（幂等，只创建不删除）。
    await ensure_test_db(settings.test_database_url)
    # NullPool：每个 session 独立新建连接，避免池化连接在 fixture/测试间复用而携带残留事务状态。
    engine = create_async_engine(
        settings.test_database_url,
        echo=False,
        poolclass=NullPool,
    )
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture(scope="session")
async def test_sessionmaker(
    test_engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture(scope="session")
async def test_schema(test_engine: AsyncEngine) -> AsyncGenerator[None, None]:
    # 只负责建表/清表结构，不播种数据。播种由 seeded_db 显式完成。
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


@pytest_asyncio.fixture
async def db_session(
    test_schema: None,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    async with test_sessionmaker() as session:
        yield session


@pytest_asyncio.fixture
async def seeded_db(
    test_schema: None,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    # 幂等播种：需要预置模拟数据的测试显式依赖本 fixture，普通测试不自动播种。
    await init_data.main(test_sessionmaker)
    async with test_sessionmaker() as session:
        yield session
