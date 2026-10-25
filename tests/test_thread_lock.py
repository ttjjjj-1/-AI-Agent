"""Day 17 G-3：同一 thread 的并发 confirm 只能有一个赢家。

红测：未加锁时两个 confirm 都可能走完（或至少不会返回
`confirmation_in_progress`）；加锁后必须恰好一个 200、一个 409。
"""

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import build_agent_graph
from app.api.deps import get_agent_graph
from app.core.checkpointer import _assert_same_database, postgres_checkpointer_lifespan
from app.core.config import get_settings
from app.main import app as fastapi_app
from app.tools import control_tools
from tests._llm_stub import StubLLM, text, tool_calls


class _FakeSession:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSessionFactory:
    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> _FakeSession:
        self.calls += 1
        return _FakeSession()


class SlowAnalysisLLM:
    """包一层 StubLLM；只在 analysis 调用时 sleep，保证赢家持锁期间输家能撞上锁。"""

    def __init__(self, inner: StubLLM, delay: float = 1.0) -> None:
        self.inner = inner
        self.delay = delay
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs: Any) -> Any:
        messages = kwargs.get("messages") or []
        if messages and "结果分析器" in str(messages[0].get("content", "")):
            time.sleep(self.delay)
        return self.inner.chat.completions.create(**kwargs)


@pytest.fixture
def fake_device(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_device_or_raise(session: object, device_id: int) -> SimpleNamespace:
        return SimpleNamespace(id=device_id, device_code="SIM-001", name="模拟压缩机")

    monkeypatch.setattr(
        control_tools.device_service, "get_device_or_raise", fake_get_device_or_raise
    )


async def test_two_concurrent_confirms_one_wins_one_409(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    fake_device: None,
) -> None:
    settings = get_settings()
    thread_id = uuid4().hex
    factory = FakeSessionFactory()
    inner = StubLLM(
        [
            json.dumps({"intent": "device_control", "device_id": 3}),
            tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
            text("已按人工确认执行模拟停机，未操作真实设备。"),
        ]
    )

    async with postgres_checkpointer_lifespan(settings.test_postgres_conninfo) as saver:
        graph = build_agent_graph(
            llm=SlowAnalysisLLM(inner, delay=1.0),
            session_factory=factory,
            checkpointer=saver,
            observability_factory=test_sessionmaker,
        )
        fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph
        try:
            chat = await api_client.post(
                "/api/v1/agent/chat",
                json={"message": "把 3 号机停机"},
            )
            assert chat.status_code == 200
            body = chat.json()
            assert body["answer_status"] == "pending_confirmation"
            thread_id = body["thread_id"]
            approval_id = body["pending_confirmation"]["approval_id"]
            payload = {
                "thread_id": thread_id,
                "approval_id": approval_id,
                "approved": True,
            }

            first, second = await asyncio.gather(
                api_client.post("/api/v1/agent/confirm", json=payload),
                api_client.post("/api/v1/agent/confirm", json=payload),
            )

            assert sorted([first.status_code, second.status_code]) == [200, 409], (
                first.text,
                second.text,
            )
            conflict = first if first.status_code == 409 else second
            assert conflict.json()["detail"]["code"] == "confirmation_in_progress"
            assert factory.calls == 1, "只有赢家执行一次模拟工具"
            assert len(inner.requests) == 3, "intent + proposal + 赢家 analysis；输家不应调模型"
        finally:
            fastapi_app.dependency_overrides.pop(get_agent_graph, None)
            await saver.adelete_thread(thread_id)


def test_same_database_guard_accepts_matching_host_port_db() -> None:
    _assert_same_database(
        SimpleNamespace(
            database_url="postgresql+asyncpg://u:p@localhost:5432/smartops",
            postgres_conninfo="postgresql://u:p@localhost:5432/smartops",
        )
    )


def test_same_database_guard_rejects_mismatched_db() -> None:
    with pytest.raises(RuntimeError, match="同一个 PostgreSQL"):
        _assert_same_database(
            SimpleNamespace(
                database_url="postgresql+asyncpg://u:p@localhost:5432/smartops",
                postgres_conninfo="postgresql://u:p@localhost:5432/other_db",
            )
        )
