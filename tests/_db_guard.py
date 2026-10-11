"""测试数据库安全护栏。

在任何测试 Engine 创建、数据库连接或 drop/create 之前，
必须先确认测试库配置安全：测试库名必须是合法 PostgreSQL 标识符、
必须包含 "test"、且必须与开发库名不同。

任何一项无法确认时立即失败关闭（抛 UnsafeTestDatabaseError），
且错误信息绝不包含数据库 URL、用户名或密码。
"""

from __future__ import annotations

import re

from sqlalchemy.engine.url import make_url

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


class UnsafeTestDatabaseError(RuntimeError):
    """测试数据库配置不安全，拒绝继续执行。"""


def _database_name(url: str) -> str:
    try:
        name = make_url(url).database
    except Exception as exc:  # 解析失败即视为无法确认安全
        raise UnsafeTestDatabaseError("无法解析数据库配置，已拒绝运行测试。") from exc
    if not name:
        raise UnsafeTestDatabaseError("配置中缺少数据库名，已拒绝运行测试。")
    return name


def assert_safe_test_database(database_url: str, test_database_url: str) -> None:
    dev_name = _database_name(database_url)
    test_name = _database_name(test_database_url)

    if not _IDENTIFIER_RE.match(test_name):
        raise UnsafeTestDatabaseError(
            f"测试数据库名 {test_name!r} 不是合法的 PostgreSQL 标识符，已拒绝运行测试。"
        )
    if "test" not in test_name.lower():
        raise UnsafeTestDatabaseError(
            f"测试数据库名 {test_name!r} 不包含 'test'，已拒绝运行测试。"
        )
    if test_name == dev_name:
        raise UnsafeTestDatabaseError(
            f"测试数据库名 {test_name!r} 与开发数据库名相同，已拒绝运行测试。"
        )
