"""确保测试数据库存在（幂等：只创建，不删除、不重建）。

CREATE DATABASE 必须在 autocommit 下执行，而 asyncpg 连接默认即为 autocommit，
因此这里直接使用 asyncpg 而非 SQLAlchemy 引擎（后者会开启隐式事务）。

所有连接参数均从 Settings 解析出的 TEST_DATABASE_URL 派生，不硬编码任何凭据；
目标库名在用于 CREATE DATABASE 前必须通过合法标识符校验。
"""

from __future__ import annotations

import re

import asyncpg
from sqlalchemy.engine.url import make_url

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
MAINTENANCE_DB = "postgres"


def _validated_target_name(test_database_url: str) -> str:
    name = make_url(test_database_url).database
    if not name or not _IDENTIFIER_RE.match(name):
        raise RuntimeError(f"测试数据库名 {name!r} 不是合法标识符，已拒绝创建。")
    return name


async def ensure_test_db(test_database_url: str) -> None:
    target_name = _validated_target_name(test_database_url)
    url = make_url(test_database_url)

    try:
        conn = await asyncpg.connect(
            host=url.host,
            port=url.port or 5432,
            user=url.username,
            password=url.password,
            database=MAINTENANCE_DB,
        )
    except Exception as exc:
        raise RuntimeError(
            "无法连接 PostgreSQL 维护库（请确认服务已启动且凭据正确）。"
        ) from exc

    try:
        exists = await conn.fetchval(
            "SELECT 1 FROM pg_database WHERE datname = $1", target_name
        )
        if exists:
            return
        try:
            await conn.execute(f"CREATE DATABASE {target_name}")
        except asyncpg.InsufficientPrivilegeError as exc:
            raise RuntimeError(
                f"权限不足，无法创建测试数据库 {target_name!r}（需要 CREATEDB 权限）。"
            ) from exc
    finally:
        await conn.close()
