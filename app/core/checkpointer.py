"""M-9：生产 checkpointer 的 PostgresSaver 装配。

双轨：
- 生产：FastAPI lifespan 打开 `AsyncConnectionPool`，创建 `AsyncPostgresSaver`，
  调用 `setup()` 建 LangGraph 自己的 checkpoint 表；
- 测试：默认仍用 `MemorySaver`（`app/api/deps.py` 的 holder），只有 M-9 专项测试
  显式使用 PostgresSaver。这样 70+ 既有用例不被拖慢，也不必连库。

`setup()` 建的表（checkpoints / checkpoint_writes / checkpoint_blobs /
checkpoint_migrations）**不在 Alembic 迁移链里**，由 LangGraph 包自己的
`checkpoint_migrations` 管理；这是刻意接受的双轨。
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg_pool import AsyncConnectionPool
from sqlalchemy.engine import make_url

from app.core.config import get_settings

CHECKPOINT_POOL_MIN_SIZE = 1
CHECKPOINT_POOL_MAX_SIZE = 5


def _database_identity(url: str) -> tuple[str | None, int | None, str | None]:
    parsed = make_url(url)
    return parsed.host, parsed.port, parsed.database


def _assert_same_database(settings: object) -> None:
    """生产锁与 checkpoint 必须在同一个 PostgreSQL 实例/库。

    G-3 的 advisory lock 走 SQLAlchemy `database_url`，checkpoint 走
    `postgres_conninfo`；两者不同库时锁是“锁在另一个库上”，等于没锁。
    """
    async_identity = _database_identity(getattr(settings, "database_url"))
    checkpoint_identity = _database_identity(getattr(settings, "postgres_conninfo"))
    if async_identity != checkpoint_identity:
        raise RuntimeError(
            "database_url 与 postgres_conninfo 必须指向同一个 PostgreSQL 数据库"
            "（host/port/database 不一致）"
        )


def _reject_proactor_loop() -> None:
    """Windows 上直接给 psycopg 一个可读的失败原因，而不是 30 秒 pool timeout。"""
    if sys.platform == "win32" and isinstance(
        asyncio.get_running_loop(), asyncio.ProactorEventLoop
    ):
        raise RuntimeError(
            "psycopg 异步不支持 ProactorEventLoop；请用 scripts/run_server.py "
            "或 WindowsSelectorEventLoopPolicy 启动"
        )


@asynccontextmanager
async def postgres_checkpointer_lifespan(
    conninfo: str | None = None,
) -> AsyncIterator[AsyncPostgresSaver]:
    """打开池、建 saver、跑 setup，退出时关闭池。

    `conninfo` 可显式传入（测试库）；生产不传时取 `settings.postgres_conninfo`。
    连接失败或 setup 失败向上抛，让应用启动失败而不是静默退回内存。
    """
    settings = get_settings()
    _reject_proactor_loop()
    if conninfo is None:
        _assert_same_database(settings)
    pool = AsyncConnectionPool(
        conninfo=conninfo or settings.postgres_conninfo,
        open=False,
        min_size=CHECKPOINT_POOL_MIN_SIZE,
        max_size=CHECKPOINT_POOL_MAX_SIZE,
        kwargs={"autocommit": True, "prepare_threshold": 0},
    )
    await pool.open()
    try:
        await pool.wait()
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()
