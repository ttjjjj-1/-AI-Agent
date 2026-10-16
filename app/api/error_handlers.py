"""把领域异常翻译为 HTTP 响应。未预期异常只返回固定文案，细节仅进服务端日志。"""

import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.core.exceptions import NotFoundError
from app.core.llm import LLMConfigError

logger = logging.getLogger(__name__)


async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


async def llm_config_error_handler(request: Request, exc: LLMConfigError) -> JSONResponse:
    # 503 而非 500：配置缺失是"暂时不可用"（补上 Key 即自愈），不是服务端故障。
    # 该异常消息本身经设计不含密钥/连接信息（app/core/llm.py），可以原样出站。
    return JSONResponse(status_code=503, content={"detail": str(exc)})


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    # 显式传 exc_info=exc 而非 logger.exception()：后者读的是当前 except 块的环境异常，
    # handler 被直接调用（非中间件捕获路径）时会记成 "NoneType: None"，丢掉真正的堆栈。
    logger.error(
        "Unhandled error on %s %s", request.method, request.url.path, exc_info=exc
    )
    return JSONResponse(status_code=500, content={"detail": "Internal server error"})


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(NotFoundError, not_found_handler)
    app.add_exception_handler(LLMConfigError, llm_config_error_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
