"""Day 15 D 线：D-3 意图级 HITL 与可观测性的合并级验收。

全部走 `api_client`（HTTP/ASGI）+ 桩 LLM + 测试库；零真机。
图同时注入业务会话（模拟控制工具用）与 observability 工厂（测试库），
验证两件事在同一条请求链上同时成立：
- D-3：device_control → pending → confirm → 模拟工具执行；
- 可观测性：paused/ok 两条 run 落库，事件含 proposal 的 tool_gated 与 execute_approved 的 tool_executed。
"""

import json
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import build_agent_graph
from app.api.deps import get_agent_graph
from app.main import app as fastapi_app
from app.tools import control_tools
from tests._llm_stub import StubLLM, text, tool_calls


class _FakeSession:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSessionFactory:
    """模拟控制工具只查设备档案；这里给它的业务会话。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> _FakeSession:
        self.calls += 1
        return _FakeSession()


class ForbiddenSessionFactory:
    def __call__(self) -> None:
        raise AssertionError("这条路径不应创建业务数据库会话")


@pytest.fixture
def fake_device(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_device_or_raise(session: object, device_id: int) -> SimpleNamespace:
        return SimpleNamespace(id=device_id, device_code="SIM-001", name="模拟压缩机")

    monkeypatch.setattr(
        control_tools.device_service, "get_device_or_raise", fake_get_device_or_raise
    )


def _intent(name: str, device_id: int | None = None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _normal_turn(reply: str = "结论：正常。") -> list:
    return [_intent("device_health_summary"), text(""), text(reply)]


def _control_turn(reply: str = "已按人工确认执行模拟停机；未操作真实设备。") -> list:
    return [
        _intent("device_control", 3),
        tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
        text(reply),
    ]


def _install(
    llm: StubLLM,
    *,
    session_factory: object,
    observability_factory: object,
) -> None:
    graph = build_agent_graph(
        llm=llm,
        session_factory=session_factory,
        checkpointer=MemorySaver(),
        observability_factory=observability_factory,
    )
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph


async def _runs(client: AsyncClient, thread_id: str) -> dict:
    response = await client.get(f"/api/v1/agent/threads/{thread_id}/runs")
    assert response.status_code == 200
    return response.json()


async def _detail(client: AsyncClient, run_id: str) -> dict:
    response = await client.get(f"/api/v1/agent/runs/{run_id}")
    assert response.status_code == 200
    return response.json()


async def test_normal_turn_persists_run_and_llm_events(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _install(
        StubLLM(_normal_turn()),
        session_factory=ForbiddenSessionFactory(),
        observability_factory=test_sessionmaker,
    )

    chat = await api_client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})
    assert chat.status_code == 200
    thread_id = chat.json()["thread_id"]

    listing = await _runs(api_client, thread_id)
    assert listing["total"] == 1
    item = listing["items"][0]
    assert item["status"] == "ok"
    assert item["final_answer"] == "结论：正常。"

    detail = await _detail(api_client, item["run_id"])
    events = detail["events"]
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    nodes = {event["node"] for event in events if event["type"] == "llm_call"}
    assert {"intent", "executor", "analysis"} <= nodes


async def test_intent_level_hitl_and_observability_link_two_runs(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    fake_device: None,
) -> None:
    factory = FakeSessionFactory()
    _install(
        StubLLM(_control_turn()),
        session_factory=factory,
        observability_factory=test_sessionmaker,
    )

    chat = await api_client.post(
        "/api/v1/agent/chat", json={"message": "把 3 号机停机"}
    )
    assert chat.status_code == 200
    pending_body = chat.json()
    assert pending_body["answer_status"] == "pending_confirmation"
    assert pending_body["pending_confirmation"]["tool"] == "simulated_device_control"
    thread_id = pending_body["thread_id"]
    approval_id = pending_body["pending_confirmation"]["approval_id"]
    assert factory.calls == 0, "提案阶段不应执行工具"

    paused = await _runs(api_client, thread_id)
    assert paused["total"] == 1
    paused_item = paused["items"][0]
    assert paused_item["status"] == "paused"
    paused_detail = await _detail(api_client, paused_item["run_id"])
    gated = [
        event
        for event in paused_detail["events"]
        if event["type"] == "tool_gated"
    ]
    assert gated and gated[0]["payload"]["source"] == "proposal"

    confirm = await api_client.post(
        "/api/v1/agent/confirm",
        json={
            "thread_id": thread_id,
            "approval_id": approval_id,
            "approved": True,
        },
    )
    assert confirm.status_code == 200
    assert confirm.json()["answer_status"] == "ok"
    assert factory.calls == 1, "确认后必须真的执行一次模拟工具"

    after = await _runs(api_client, thread_id)
    assert after["total"] == 2
    statuses = {item["status"] for item in after["items"]}
    assert statuses == {"paused", "ok"}

    resumed = next(item for item in after["items"] if item["status"] == "ok")
    resumed_detail = await _detail(api_client, resumed["run_id"])
    executed = [
        event
        for event in resumed_detail["events"]
        if event["type"] == "tool_executed"
    ]
    assert executed
    assert executed[0]["tool"] == "simulated_device_control"
    assert executed[0]["status"] == "executed"
    assert executed[0]["node"] == "execute_approved"
