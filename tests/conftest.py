import asyncio
import sys
from collections.abc import AsyncGenerator

# M-9：psycopg3 的异步连接不支持 Windows 默认 ProactorEventLoop。
# 在 pytest-asyncio 创建 session 级 loop 之前切到 Selector；既有的 asyncpg 用例同样可用。
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import Base, get_db
from app.main import app as fastapi_app
from app.models import Device, DeviceHistory, Alarm, WorkOrder
from scripts import init_data
from scripts.ensure_test_db import ensure_test_db
from tests._db_guard import assert_safe_test_database

settings = get_settings()
# 纯逻辑护栏：不连接数据库，导入 conftest 即校验配置安全，失败则直接抛异常。
assert_safe_test_database(settings.database_url, settings.test_database_url)


async def _truncate(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    # 按外键逆序删除，避免子表先于父表清空时的约束冲突。仅作用于测试库。
    async with sessionmaker() as session:
        for table in reversed(Base.metadata.sorted_tables):
            await session.execute(table.delete())
        await session.commit()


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


@pytest_asyncio.fixture
async def api_db(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncSession, None]:
    # 提交型会话：API 请求走 override 出来的独立连接，只 flush 未 commit 的数据对它不可见。
    # 依赖 api_client 是为了固定装配顺序——先清表再播种，且清表收尾在会话关闭之后。
    async with test_sessionmaker() as session:
        yield session


@pytest_asyncio.fixture
async def api_client(
    test_schema: None,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> AsyncGenerator[AsyncClient, None]:
    # test_schema 是 session 级且不逐用例清理，前面用例 commit 过的行会残留，
    # 使 total / 计数无法精确断言；按外键逆序清空四张表。
    # 收尾再清一次：init_data 的 create_alarms/create_work_orders 见到任意已存在行
    # 就整体跳过播种，残留会污染后续 test_init_data 的断言。
    await _truncate(test_sessionmaker)

    async def override_get_db() -> AsyncGenerator[AsyncSession, None]:
        async with test_sessionmaker() as session:
            yield session

    # 覆盖 get_db 是第二道护栏：API 测试的连接只可能来自 test_sessionmaker。
    fastapi_app.dependency_overrides[get_db] = override_get_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            yield client
    finally:
        fastapi_app.dependency_overrides.clear()
        await _truncate(test_sessionmaker)
