"""M-9：PostgresSaver 的跨实例持久化与 lifespan 装配测试。

三条用例分别钉住：
1. 普通回合的 history/final_answer 在关闭 saver1、另开 saver2 后仍可恢复；
2. HITL 的 pending interrupt 跨 saver 实例不丢（这是"人工确认不能因重启蒸发"的底线）；
3. FastAPI lifespan 真的把 PostgresSaver 装进 deps，并在退出时恢复 MemorySaver。

零真机、零网络：LLM 全部用 `StubLLM`，工具路径用 `ForbiddenSessionFactory`——
一旦暂停/恢复路径碰了业务库，会立刻炸而不是静默通过。
"""

import asyncio
import json
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver

import app.main as main_module
from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.api import deps
from app.api.deps import get_agent_graph
from app.core import checkpointer as checkpointer_module
from app.core.checkpointer import postgres_checkpointer_lifespan
from app.core.config import get_settings
from app.main import app as fastapi_app
from tests._llm_stub import StubLLM, text, tool_calls

settings = get_settings()


class ForbiddenSessionFactory:
    """checkpoint 用例不应创建任何业务数据库会话；碰了就立刻失败。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        raise AssertionError("PostgresSaver 测试不应创建业务数据库会话")


def _cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


async def test_postgres_saver_restores_history_across_instances(test_schema: None) -> None:
    """saver1 写入的回合完成后，saver2（新池、新实例）能读回同一份 history。"""
    tid = uuid4().hex
    factory = ForbiddenSessionFactory()
    cfg = _cfg(tid)

    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver1:
        graph = build_agent_graph(
            llm=StubLLM(
                [
                    json.dumps({"intent": "unknown", "device_id": None}),
                    text("结论一。"),
                ]
            ),
            session_factory=factory,
            checkpointer=saver1,
        )
        out = await graph.ainvoke(new_agent_state("你好"), cfg)

        assert len(out["history"]) == 1
        assert out["final_answer"] == "结论一。"

    # 第一个池已关闭。新实例必须从数据库而不是进程内存里恢复。
    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver2:
        try:
            graph2 = build_agent_graph(
                # 第二段不调模型：脚本留空，一旦被调用会 IndexError 暴露出来。
                llm=StubLLM([]),
                session_factory=factory,
                checkpointer=saver2,
            )
            snapshot = await graph2.aget_state(cfg)

            assert len(snapshot.values["history"]) == 1
            assert snapshot.values["final_answer"] == "结论一。"
            assert snapshot.values["history"][0]["user_input"] == "你好"
        finally:
            await saver2.adelete_thread(tid)

    assert factory.calls == 0, "整条只读路径都不应创建业务数据库会话"


async def test_postgres_saver_keeps_hitl_pending_across_instances(
    test_schema: None,
) -> None:
    """pending interrupt 存在 checkpoint 里：换 saver 实例后仍停在同一个闸门。"""
    tid = uuid4().hex
    factory = ForbiddenSessionFactory()
    cfg = _cfg(tid)

    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver1:
        graph = build_agent_graph(
            llm=StubLLM(
                [
                    json.dumps({"intent": "device_control", "device_id": 3}),
                    tool_calls(
                        ("simulated_device_control", {"device_id": 3, "action": "stop"})
                    ),
                ]
            ),
            session_factory=factory,
            checkpointer=saver1,
        )
        await graph.ainvoke(new_agent_state("把 3 号机停机"), cfg)
        snapshot = await graph.aget_state(cfg)

        assert len(snapshot.interrupts) == 1
        pending = snapshot.interrupts[0].value
        assert pending["tool"] == "simulated_device_control"
        assert pending["args"] == {"device_id": 3, "action": "stop"}

    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver2:
        try:
            graph2 = build_agent_graph(
                llm=StubLLM([]),
                session_factory=factory,
                checkpointer=saver2,
            )
            restored = await graph2.aget_state(cfg)

            assert len(restored.interrupts) == 1, "跨实例 pending 不能丢"
            pending2 = restored.interrupts[0].value
            assert pending2["tool"] == pending["tool"]
            assert pending2["args"] == pending["args"]
            assert pending2["approval_id"] == pending["approval_id"]
            assert pending2["call_id"] == pending["call_id"]
        finally:
            await saver2.adelete_thread(tid)

    assert factory.calls == 0, "等待确认阶段不应执行工具、也不应创建会话"


async def test_lifespan_installs_and_resets_checkpointer(
    monkeypatch,
) -> None:
    """真实 lifespan 不连库：用假 context manager 验证装配点与退出恢复。"""
    fake_saver = object()

    @asynccontextmanager
    async def fake_lifespan() -> AsyncIterator[object]:
        yield fake_saver

    monkeypatch.setattr(
        main_module, "postgres_checkpointer_lifespan", fake_lifespan
    )
    test_app = main_module.create_app()

    async with test_app.router.lifespan_context(test_app):
        assert deps.get_agent_checkpointer() is fake_saver

    # 退出后必须回到 MemorySaver，避免已关闭的池被后续直接构图引用。
    assert isinstance(deps.get_agent_checkpointer(), MemorySaver)
    assert deps.get_agent_checkpointer() is not fake_saver


def test_reject_proactor_loop_error_mentions_run_server(monkeypatch) -> None:
    """Windows 上给 psycopg 一个 Proactor loop，守卫必须立即报可读错误。"""
    if sys.platform != "win32":
        pytest.skip("ProactorEventLoop 只在 Windows 存在")

    proactor = asyncio.ProactorEventLoop()
    try:
        monkeypatch.setattr(
            checkpointer_module.asyncio, "get_running_loop", lambda: proactor
        )
        with pytest.raises(RuntimeError, match="scripts/run_server.py"):
            checkpointer_module._reject_proactor_loop()
    finally:
        proactor.close()


def _install_graph(graph: Any) -> None:
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph


async def test_http_unknown_thread_chat_404_and_no_checkpoint(
    test_schema: None, api_client: AsyncClient
) -> None:
    """O-2 核心：真实 PostgresSaver 下，未知 thread 不会实化空 checkpoint。"""
    thread_id = uuid4().hex
    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver:
        graph = build_agent_graph(
            llm=StubLLM([]),
            session_factory=ForbiddenSessionFactory(),
            checkpointer=saver,
        )
        _install_graph(graph)
        try:
            response = await api_client.post(
                "/api/v1/agent/chat",
                json={"message": "3 号机怎么样", "thread_id": thread_id},
            )

            assert response.status_code == 404
            assert response.json() == {"detail": f"Session not found: {thread_id}"}
            assert await saver.aget_tuple(_cfg(thread_id)) is None
        finally:
            fastapi_app.dependency_overrides.pop(get_agent_graph, None)
            await saver.adelete_thread(thread_id)


async def test_http_known_thread_200_then_no_pending_409_then_delete_404(
    test_schema: None, api_client: AsyncClient
) -> None:
    """正向控制 + adelete_thread：404 有区分力，不是“路由永远 404”。"""
    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver:
        graph = build_agent_graph(
            llm=StubLLM(
                [
                    json.dumps({"intent": "unknown", "device_id": None}),
                    text("结论。"),
                ]
            ),
            session_factory=ForbiddenSessionFactory(),
            checkpointer=saver,
        )
        _install_graph(graph)
        thread_id = uuid4().hex
        try:
            chat = await api_client.post(
                "/api/v1/agent/chat", json={"message": "你好"}
            )
            assert chat.status_code == 200
            thread_id = chat.json()["thread_id"]

            no_pending = await api_client.post(
                "/api/v1/agent/confirm",
                json={
                    "thread_id": thread_id,
                    "approval_id": "0" * 32,
                    "approved": True,
                },
            )
            assert no_pending.status_code == 409
            assert "没有待确认" in no_pending.json()["detail"]

            await saver.adelete_thread(thread_id)
            after_delete = await api_client.post(
                "/api/v1/agent/confirm",
                json={
                    "thread_id": thread_id,
                    "approval_id": "0" * 32,
                    "approved": True,
                },
            )
            assert after_delete.status_code == 404
        finally:
            fastapi_app.dependency_overrides.pop(get_agent_graph, None)
            await saver.adelete_thread(thread_id)


async def test_http_unknown_thread_confirm_and_cancel_404(
    test_schema: None, api_client: AsyncClient
) -> None:
    thread_id = uuid4().hex
    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver:
        graph = build_agent_graph(
            llm=StubLLM([]),
            session_factory=ForbiddenSessionFactory(),
            checkpointer=saver,
        )
        _install_graph(graph)
        try:
            confirm = await api_client.post(
                "/api/v1/agent/confirm",
                json={
                    "thread_id": thread_id,
                    "approval_id": "0" * 32,
                    "approved": True,
                },
            )
            cancel = await api_client.post(
                "/api/v1/agent/cancel",
                json={"thread_id": thread_id, "approval_id": "0" * 32},
            )

            assert confirm.status_code == 404
            assert cancel.status_code == 404
            assert await saver.aget_tuple(_cfg(thread_id)) is None
        finally:
            fastapi_app.dependency_overrides.pop(get_agent_graph, None)
            await saver.adelete_thread(thread_id)


async def test_http_checkpoint_db_failure_returns_500_not_404(
    test_schema: None, api_client: AsyncClient
) -> None:
    """存储层不可用是 500，不是 404；不能把“查不了”伪装成“会话不存在”。"""
    thread_id = uuid4().hex
    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver:
        graph = build_agent_graph(
            llm=StubLLM([]),
            session_factory=ForbiddenSessionFactory(),
            checkpointer=saver,
        )
        _install_graph(graph)
        try:
            # 关闭 saver 的池，模拟 checkpoint 库不可用；锁仍走 api_client 的测试库。
            await saver.conn.close()
            # generic exception handler 会返回 500；ASGITransport 默认会先抛异常。
            async with AsyncClient(
                transport=ASGITransport(
                    app=fastapi_app, raise_app_exceptions=False
                ),
                base_url="http://test",
            ) as client:
                response = await client.post(
                    "/api/v1/agent/confirm",
                    json={
                        "thread_id": thread_id,
                        "approval_id": "0" * 32,
                        "approved": True,
                    },
                )

            assert response.status_code == 500
            assert response.json() == {"detail": "Internal server error"}
        finally:
            fastapi_app.dependency_overrides.pop(get_agent_graph, None)
