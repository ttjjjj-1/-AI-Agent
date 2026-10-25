"""启动入口：Windows 上先设 Selector policy，再给 uvicorn 一个 Selector loop factory。

原因：M-9 的 PostgresSaver 走 psycopg3 异步连接，psycopg 不支持 Windows 默认的
ProactorEventLoop。仅设 policy 不够——uvicorn 0.54 在 Windows 上会显式返回
ProactorEventLoop；本脚本同时传入自定义 `loop=`。直接 `uvicorn app.main:app`
会在 lifespan 启动阶段立即抛 RuntimeError；请用本脚本启动，不要等 PoolTimeout。
"""

from __future__ import annotations

import asyncio
import sys

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

import uvicorn

from app.core.config import get_settings


def selector_loop_factory(use_subprocess: bool = False) -> asyncio.AbstractEventLoop:
    """给 uvicorn 一个 Selector loop 实例。

    只设 policy 不够：uvicorn 0.54 的 asyncio loop factory 在 Windows 上会直接返回
    ProactorEventLoop（见 `uvicorn.loops.asyncio`），绕过 policy。
    自定义 `loop=` 字符串时，uvicorn 把本函数直接交给 `asyncio.Runner`，由 Runner
    无参调用，所以这里必须返回**实例**而不是 `SelectorEventLoop` 类。
    """
    return asyncio.SelectorEventLoop()


def main() -> None:
    settings = get_settings()
    uvicorn.run(
        "app.main:app",
        host=settings.host,
        port=settings.port,
        reload=False,
        loop="scripts.run_server:selector_loop_factory",
    )


if __name__ == "__main__":
    main()
