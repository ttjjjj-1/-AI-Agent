from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api import health
from app.api.deps import reset_agent_checkpointer, set_agent_checkpointer
from app.api.error_handlers import register_exception_handlers
from app.api.routes import api_router
from app.core.checkpointer import postgres_checkpointer_lifespan
from app.core.config import get_settings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """生产启动：打开 PostgresSaver 连接池并替换测试用 MemorySaver 默认值。

    池与 setup 的生命周期都收在 lifespan；连接失败让启动失败，不静默退回内存。
    退出时先恢复 MemorySaver（并清构图缓存），再由 context manager 关闭池。
    """
    async with postgres_checkpointer_lifespan() as saver:
        set_agent_checkpointer(saver)
        try:
            yield
        finally:
            reset_agent_checkpointer()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version=settings.version,
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.include_router(health.router)
    app.include_router(api_router)
    register_exception_handlers(app)
    return app


app = create_app()
