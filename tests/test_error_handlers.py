"""异常处理器的行为与安全属性测试。

重点不是"有没有 handler"，而是两条可验证的契约：
1. NotFoundError 端到端翻成 404，body 是可读的业务语义。
2. 未预期异常端到端翻成 500，body 是固定文案——DSN/密码只进服务端日志，不出现在响应里。
"""

import json
import logging
from typing import Any, Callable

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.error_handlers import (
    not_found_handler,
    register_exception_handlers,
    unhandled_exception_handler,
)
from app.core.database import get_db
from app.core.exceptions import DeviceNotFoundError, NotFoundError
from app.main import app as fastapi_app

# 合成串，不是真实配置；断言的是"这类信息不会进响应体"。
FAKE_DSN = "postgresql+asyncpg://smartops:sup3r-s3cret@db-host:5432/smartops"


class FakeRequest:
    """handler 只读 method / url.path，不需要真的 Starlette Request。"""

    method = "GET"

    class url:  # noqa: N801 - 模仿 Starlette 的 request.url.path 形状
        path = "/api/v1/devices/1"


async def render(handler: Callable, exc: Any) -> tuple[int, str]:
    """调用 handler，返回它产出的 (status_code, body_text)。

    JSONResponse 在构造时就已渲染 body，无需再跑一遍 ASGI send 协议；
    真实的传输链路由下面的 end_to_end 用例覆盖。
    """
    response = await handler(FakeRequest(), exc)
    return response.status_code, response.body.decode()


async def test_register_exception_handlers_wires_both_entries() -> None:
    app = FastAPI()

    register_exception_handlers(app)

    assert app.exception_handlers[NotFoundError] is not_found_handler
    assert app.exception_handlers[Exception] is unhandled_exception_handler


async def test_production_app_has_handlers_registered() -> None:
    assert fastapi_app.exception_handlers[NotFoundError] is not_found_handler
    assert fastapi_app.exception_handlers[Exception] is unhandled_exception_handler


async def test_not_found_handler_renders_404_with_business_message() -> None:
    status, body = await render(not_found_handler, DeviceNotFoundError(7))

    assert status == 404
    assert json.loads(body) == {"detail": "Device not found: 7"}


async def test_not_found_handler_covers_subclass_via_base_registration() -> None:
    # 只注册基类 NotFoundError，子类异常也必须能命中（Starlette 按 MRO 查找）。
    app = FastAPI()
    register_exception_handlers(app)

    handler = app.exception_handlers[NotFoundError]
    status, body = await render(handler, DeviceNotFoundError(42))

    assert status == 404
    assert json.loads(body) == {"detail": "Device not found: 42"}


async def test_unhandled_handler_hides_details_but_keeps_server_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.ERROR, logger="app.api.error_handlers"):
        status, body = await render(unhandled_exception_handler, RuntimeError(FAKE_DSN))

    assert status == 500
    assert json.loads(body) == {"detail": "Internal server error"}
    assert "sup3r-s3cret" not in body
    # 不是靠吞异常来"变干净"：原始异常必须留在服务端日志里。
    assert FAKE_DSN in caplog.text


async def test_not_found_is_404_end_to_end(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/v1/devices/424242")

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found: 424242"}
    assert "asyncpg" not in response.text
    assert "sup3r-s3cret" not in response.text


async def test_unhandled_exception_is_500_end_to_end_without_leak(
    test_schema: None, caplog: pytest.LogCaptureFixture
) -> None:
    async def exploding_get_db() -> AsyncSession:
        raise RuntimeError(FAKE_DSN)

    fastapi_app.dependency_overrides[get_db] = exploding_get_db
    # ServerErrorMiddleware 发完响应后会重新抛出原异常；
    # 关掉 raise_app_exceptions 才能拿到 500 响应本身。
    transport = ASGITransport(app=fastapi_app, raise_app_exceptions=False)
    try:
        with caplog.at_level(logging.ERROR, logger="app.api.error_handlers"):
            async with AsyncClient(transport=transport, base_url="http://test") as client:
                response = await client.get("/api/v1/devices/1")
    finally:
        fastapi_app.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.json() == {"detail": "Internal server error"}
    assert FAKE_DSN not in response.text
    assert "sup3r-s3cret" not in response.text
    assert FAKE_DSN in caplog.text
