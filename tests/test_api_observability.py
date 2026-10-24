"""Day 15 Stage 2 C 线：Agent run 可观测性的 HTTP 契约。

覆盖：chat 正常一轮 → run 落库（ok）→ 列表 / 详情（含 llm_call 事件）；
失败轮 → failed；HITL pending → paused、confirm → 第二条 ok；未知 thread 空列表；
未知 run 404；非法 run_id / thread_id 422；记录失败 fail-open；冲突提前返回不产生 run。

全部走 `api_client`（测试库），观测工厂注入 `test_sessionmaker`——与生产
async_sessionmaker 同型；图里的业务会话仍用 ForbiddenSessionFactory，证明
可观测性落库与 Tool 查库是两条独立路径。

依赖 B 线的两件契约：`build_agent_graph(observability_factory=...)` 与节点打点
（llm_call / tool_gated / tool_executed）。事件断言一律用"至少包含"，不锁事件总数。
"""

import json
import re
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


class ForbiddenSessionFactory:
    """业务会话被调用即失败：证明正常 chat 没有偷偷跑工具查库。"""

    def __call__(self) -> None:
        raise AssertionError("这条路径不应创建业务数据库会话")


class _BrokenFactory:
    """观测落库用的工厂：调用即炸，验证 fail-open。"""

    def __call__(self) -> None:
        raise RuntimeError("observability db unavailable")


def _install(
    script: list,
    *,
    observability_factory: object = None,
    session_factory: object = None,
) -> tuple[StubLLM, object]:
    llm = StubLLM(script)
    graph = build_agent_graph(
        llm=llm,
        session_factory=session_factory or ForbiddenSessionFactory(),
        checkpointer=MemorySaver(),
        observability_factory=observability_factory,
    )
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph
    return llm, graph


def _intent_json(name: str, device_id: int | None = None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _clean_turn(reply: str) -> list:
    return [_intent_json("device_health_summary"), text(""), reply]


def _control_turn(reply: str = "已按人工确认执行模拟停机；未操作真实设备。") -> list:
    return [
        _intent_json("device_control", 3),
        tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
        text(reply),
    ]


@pytest.fixture
def fake_device(monkeypatch: pytest.MonkeyPatch) -> None:
    """确认后执行只查设备档案：用假档案，不向测试库播种。"""

    async def fake_get_device_or_raise(session: object, device_id: int) -> SimpleNamespace:
        return SimpleNamespace(id=device_id, device_code="SIM-001", name="模拟压缩机")

    monkeypatch.setattr(
        control_tools.device_service, "get_device_or_raise", fake_get_device_or_raise
    )


async def _chat(client: AsyncClient, message: str = "3 号机怎么样") -> object:
    return await client.post("/api/v1/agent/chat", json={"message": message})


def _events(detail: dict) -> list[dict]:
    return list(detail["events"])


# --- 正常一轮：落库 → 列表 → 详情 --------------------------------------------


async def test_chat_run_is_listed_and_detail_contains_llm_events(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _install(_clean_turn("结论：正常。"), observability_factory=test_sessionmaker)

    chat = await _chat(api_client)
    assert chat.status_code == 200
    thread_id = chat.json()["thread_id"]

    listing = await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")
    assert listing.status_code == 200
    body = listing.json()
    assert set(body) == {"items", "total", "page", "page_size"}
    assert (body["total"], body["page"], body["page_size"]) == (1, 1, 20)
    item = body["items"][0]
    assert re.fullmatch(r"[0-9a-f]{32}", item["run_id"])
    assert item["thread_id"] == thread_id
    assert item["status"] == "ok"
    assert item["final_answer"] == "结论：正常。"
    assert item["errors_count"] == 0
    assert item["errors_excerpt"] is None
    # tool_round 计的是进入 executor 的次数，不是工具调用数；干净一轮也走一次 executor。
    assert item["tool_round"] == 1
    assert item["started_at"] and item["ended_at"]

    detail = await api_client.get(f"/api/v1/agent/runs/{item['run_id']}")
    assert detail.status_code == 200
    data = detail.json()
    assert data["run_id"] == item["run_id"]
    events = _events(data)
    assert events, "一次正常 chat 至少应留下模型调用事件"
    assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
    llm_nodes = {event["node"] for event in events if event["type"] == "llm_call"}
    assert {"intent", "analysis"} <= llm_nodes, f"缺少意图/分析节点事件：{llm_nodes}"


async def test_failed_turn_is_recorded_as_failed_with_error_excerpt(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _install(
        [text("这不是 JSON"), "没有观测数据，只能给通用说明。"],
        observability_factory=test_sessionmaker,
    )

    chat = await _chat(api_client)
    assert chat.status_code == 200
    assert chat.json()["answer_status"] == "failed"
    thread_id = chat.json()["thread_id"]

    body = (await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")).json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["status"] == "failed"
    assert item["errors_count"] >= 1
    assert "意图识别失败" in item["errors_excerpt"]


# --- 列表 / 详情边界 ----------------------------------------------------------


async def test_unknown_thread_returns_empty_list(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/v1/agent/threads/" + "a" * 32 + "/runs")

    assert response.status_code == 200
    assert response.json() == {
        "items": [],
        "total": 0,
        "page": 1,
        "page_size": 20,
    }


async def test_unknown_run_returns_404(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _install(_clean_turn("结论。"), observability_factory=test_sessionmaker)
    await _chat(api_client)
    missing = "0" * 32

    response = await api_client.get(f"/api/v1/agent/runs/{missing}")

    assert response.status_code == 404
    assert response.json() == {"detail": f"AgentRun not found: {missing}"}


@pytest.mark.parametrize(
    "run_id",
    [
        "abc",  # 太短
        "a" * 31,
        "a" * 33,
        "A" * 32,  # uuid4().hex 只产小写
        "g" * 32,  # 非十六进制
    ],
)
async def test_invalid_run_id_returns_422(api_client: AsyncClient, run_id: str) -> None:
    response = await api_client.get(f"/api/v1/agent/runs/{run_id}")

    assert response.status_code == 422


@pytest.mark.parametrize(
    "thread_id",
    [
        "bad id!",  # 空格与标点
        "x" * 65,  # 超长
        "中文",  # 非 ASCII
    ],
)
async def test_invalid_thread_id_returns_422(
    api_client: AsyncClient, thread_id: str
) -> None:
    response = await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")

    assert response.status_code == 422


# --- 写入侧的边界 -------------------------------------------------------------


async def test_observability_failure_is_fail_open(
    api_client: AsyncClient,
) -> None:
    """记录异常不得改变响应：200 / ok 原样返回，列表为空（没有半条 run）。"""
    _install(_clean_turn("结论：正常。"), observability_factory=_BrokenFactory())

    chat = await _chat(api_client)

    assert chat.status_code == 200
    assert chat.json()["answer_status"] == "ok"
    thread_id = chat.json()["thread_id"]
    body = (await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")).json()
    assert body["total"] == 0


async def test_conflict_before_graph_call_produces_no_run(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    _install(_clean_turn("结论。"), observability_factory=test_sessionmaker)
    unknown = "f" * 32

    response = await api_client.post(
        "/api/v1/agent/chat", json={"message": "继续", "thread_id": unknown}
    )

    assert response.status_code == 404
    body = (await api_client.get(f"/api/v1/agent/threads/{unknown}/runs")).json()
    assert body["total"] == 0, "404 发生在图调用之前，不应产生 run"


async def test_paused_chat_and_resume_each_record_one_run(
    api_client: AsyncClient,
    test_sessionmaker: async_sessionmaker[AsyncSession],
    fake_device: None,
) -> None:
    """HITL 两段：pending 记 paused（含 tool_gated），confirm 再记一条 ok（含 tool_executed）。"""
    _install(
        _control_turn(),
        observability_factory=test_sessionmaker,
        session_factory=test_sessionmaker,
    )

    chat = await _chat(api_client, "把 3 号机停机")
    assert chat.status_code == 200
    body = chat.json()
    assert body["answer_status"] == "pending_confirmation"
    thread_id = body["thread_id"]
    approval_id = body["pending_confirmation"]["approval_id"]

    paused_runs = (await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")).json()
    assert paused_runs["total"] == 1
    assert paused_runs["items"][0]["status"] == "paused"
    paused_id = paused_runs["items"][0]["run_id"]
    paused_detail = (await api_client.get(f"/api/v1/agent/runs/{paused_id}")).json()
    paused_events = paused_detail["events"]
    assert "llm_call" in {event["type"] for event in paused_events}
    gated = [event for event in paused_events if event["type"] == "tool_gated"]
    assert gated, "暂停轮的详情必须能证明'工具被闸门拦下'"
    assert gated[0]["payload"]["source"] == "proposal"

    confirm = await api_client.post(
        "/api/v1/agent/confirm",
        json={"thread_id": thread_id, "approval_id": approval_id, "approved": True},
    )
    assert confirm.status_code == 200
    assert confirm.json()["answer_status"] == "ok"

    after = (await api_client.get(f"/api/v1/agent/threads/{thread_id}/runs")).json()
    assert after["total"] == 2
    assert {item["status"] for item in after["items"]} == {"paused", "ok"}
    resumed = next(item for item in after["items"] if item["status"] == "ok")
    resumed_detail = (await api_client.get(
        f"/api/v1/agent/runs/{resumed['run_id']}"
    )).json()
    resumed_events = resumed_detail["events"]
    assert "llm_call" in {event["type"] for event in resumed_events}
    assert "tool_executed" in {event["type"] for event in resumed_events}, (
        "确认后的 run 必须留下工具真正被执行的证据"
    )
