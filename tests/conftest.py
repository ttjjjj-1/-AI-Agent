from collections.abc import AsyncGenerator

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core.database import Base
from app.models import Device, DeviceHistory, Alarm, WorkOrder
from scripts import init_data

settings = get_settings()

# 测试专用 engine，仅连接 smartops_test：
# NullPool 保证每个 session 使用独立新建连接，
# 避免池化连接在 fixture/测试之间复用而携带残留事务状态。
# 生产 engine（app/core/database.py）不受影响。
test_engine = create_async_engine(
    settings.test_database_url,
    echo=False,
    poolclass=NullPool,
)
TestSession = async_sessionmaker(test_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture(scope="session", autouse=True)
async def setup_test_database():
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    # 用与生产一致的逻辑向测试库播种模拟数据，
    # 使 test_init_data 的“生产数据存在”断言有真实数据可验证。
    await init_data.main(TestSession)

    yield

    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await test_engine.dispose()


@pytest_asyncio.fixture
async def db_session() -> AsyncGenerator[AsyncSession, None]:
    async with TestSession() as session:
        yield session
