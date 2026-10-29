#!/bin/sh
# Day 24：容器启动 = 迁移（fail-fast）→ exec uvicorn。
#
# 迁移是幂等的（alembic upgrade head）；真失败只可能是 DB 连不上或迁移脚本错，
# 此时让容器退出比"起来了但查表报错"更容易归因。所以 set -e，不做 fail-open。
set -e

echo "[entrypoint] alembic upgrade head" >&2
alembic upgrade head

echo "[entrypoint] starting uvicorn on :${PORT:-8000}" >&2
exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
