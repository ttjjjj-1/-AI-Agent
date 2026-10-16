"""Day 11 Step 2：Agent HTTP 端点（POST /api/v1/agent/chat）测试。

全桩（零真机、零网络；Agent 图这条路径连库也不碰——所有脚本的 executor 都不发起
工具调用，session_factory 用 ForbiddenSessionFactory，一旦建会话直接炸）。

覆盖：新会话 / 续会话（记忆过 HTTP 层）、404（含"重启"模拟）、422、503（懒构图）、
200 三态、errors 切片同源（Q6 的"两条路径值一致"）、组合根单例同一性。
"""

import json
import re
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr

from app.agent.graph import build_agent_graph
from app.api import deps as deps_module
from app.api.deps import get_agent_graph
from app.core import config as config_module
from app.core import llm as llm_module
from app.main import app as fastapi_app
from tests._llm_stub import StubLLM, text


def intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


class ForbiddenSessionFactory:
    """被调用即失败：证 Agent 图这条路径没有碰数据库。"""

    def __call__(self) -> SimpleNamespace:
        raise AssertionError("这条路径不应创建数据库会话")


def _clean_turn(reply: str) -> list:
    """一问一答的完整回合：意图 → executor（模型没要工具）→ 结论。三笔。"""
    return [intent_json("device_health_summary", None), text(""), reply]


def _install(script: list) -> tuple[StubLLM, object]:
    """装一条桩图进依赖覆写（api_client 收尾会清掉全部覆写）。

    每条图自带独立 MemorySaver——与生产"进程级单例"相反（隔离单元不同，
    docs/http-endpoint-design.md §Q4）。
    """
    llm = StubLLM(script)
    graph = build_agent_graph(
        llm=llm, session_factory=ForbiddenSessionFactory(), checkpointer=MemorySaver()
    )
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph
    return llm, graph


def _thread_cfg(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


# --- 新会话 / 续会话 ----------------------------------------------------------


async def test_new_session_returns_thread_id_and_ok_answer(api_client: AsyncClient) -> None:
    _install(_clean_turn("结论：正常。"))

    response = await api_client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"thread_id", "answer", "answer_status", "errors"}
    assert re.fullmatch(r"[0-9a-f]{32}", body["thread_id"]), "thread_id 由服务端 uuid4 颁发"
    assert body["answer"] == "结论：正常。"
    assert body["answer_status"] == "ok"
    assert body["errors"] == []


async def test_continuation_carries_memory_across_requests(api_client: AsyncClient) -> None:
    """记忆真的过了 HTTP 这一层：第二轮 intent 的请求里必须出现第一轮问答。"""
    llm, _ = _install(_clean_turn("一号结论。") + _clean_turn("二号结论。"))

    first = await api_client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})
    tid = first.json()["thread_id"]
    second = await api_client.post(
        "/api/v1/agent/chat", json={"message": "5 号机呢", "thread_id": tid}
    )

    assert second.status_code == 200
    assert second.json()["thread_id"] == tid, "响应回显同一个 thread_id（唯一权威来源）"
    assert "意图识别器" in llm.system_prompt(3), "第 4 笔是第二轮 intent（索引 3）"
    prompt = llm.requests[3]["messages"][1]["content"]
    assert "3 号机怎么样" in prompt and "一号结论。" in prompt


async def test_unknown_thread_gets_404_without_invoking_graph(api_client: AsyncClient) -> None:
    """provided-but-unknown → 404；且 404 时不 invoke（不实化半状态会话）。"""
    _, _ = _install(_clean_turn("一号结论。"))
    first = await api_client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})
    tid = first.json()["thread_id"]

    # "进程重启"的等价物：换一个全新 saver 的图提供者——旧 thread 在新 saver 里不存在
    llm_after_restart, _ = _install(_clean_turn("不该被读到。"))

    response = await api_client.post(
        "/api/v1/agent/chat", json={"message": "5 号机呢", "thread_id": tid}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": f"Session not found: {tid}"}
    assert len(llm_after_restart.requests) == 0, "404 必须发生在图调用之前"


# --- 请求体校验 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        {},  # 缺 message
        {"message": ""},  # 空消息
        {"message": "x" * 2001},  # 超长
        {"message": "hi", "thread_id": "bad id!"},  # 非法字符
        {"message": "hi", "thread_id": "x" * 65},  # 超长 thread_id
        {"message": "hi", "thread_id": "中文"},  # 非 ASCII
    ],
)
async def test_invalid_payload_returns_422(api_client: AsyncClient, payload: dict) -> None:
    response = await api_client.post("/api/v1/agent/chat", json=payload)

    assert response.status_code == 422


async def test_message_length_boundary_2000_is_accepted(api_client: AsyncClient) -> None:
    _install(_clean_turn("结论。"))

    response = await api_client.post("/api/v1/agent/chat", json={"message": "x" * 2000})

    assert response.status_code == 200


# --- 503：懒构图（无 Key 时 /health 不受影响） --------------------------------


async def test_missing_api_key_health_ok_and_chat_503(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """懒构图的两个面：/health 与 LLM 配置解耦；缺 Key = 首个 Agent 请求 503。

    显式传 kwarg 覆盖环境变量（pydantic-settings 里 init 参数优先级最高），
    所以本机真配有 Key 也不影响本用例。
    """
    monkeypatch.setattr(
        llm_module, "get_settings", lambda: config_module.Settings(zhipuai_api_key=None)
    )
    llm_module.get_llm.cache_clear()
    deps_module.get_agent_graph.cache_clear()
    try:
        assert (await api_client.get("/health")).status_code == 200

        response = await api_client.post("/api/v1/agent/chat", json={"message": "你好"})

        assert response.status_code == 503
        assert response.json() == {"detail": "LLM 未配置：缺少 ZHIPUAI_API_KEY"}
    finally:
        llm_module.get_llm.cache_clear()
        deps_module.get_agent_graph.cache_clear()


# --- 200 三态 -----------------------------------------------------------------


async def test_error_turn_reports_failed_with_reasons_in_body(api_client: AsyncClient) -> None:
    """errors 非空（answer 也在）→ failed，errors 照给（"没取到数据"的原因是回答的一部分）。"""
    _install([text("这不是 JSON"), "没有观测数据，只能给通用说明。"])

    response = await api_client.post("/api/v1/agent/chat", json={"message": "随便看看"})

    assert response.status_code == 200
    body = response.json()
    assert body["answer_status"] == "failed"
    assert any("意图识别失败" in error for error in body["errors"])
    assert body["answer"] == "没有观测数据，只能给通用说明。"


class _FakeGraph:
    """路由层边界样例专用：真管线按设计必写非空 final_answer，"answer 空"这一格
    今天不可达（docs/http-endpoint-design.md §Q6 的观测口）。用假图钉住映射：
    answer 空 → 仍 200、answer 为 null、answer_status=failed。"""

    def __init__(self, final_state: dict) -> None:
        self._final_state = final_state

    async def aget_state(self, config: dict) -> SimpleNamespace:
        return SimpleNamespace(values={"sentinel": True})

    async def ainvoke(self, graph_input: dict, config: dict) -> dict:
        return self._final_state


async def test_blank_answer_maps_to_null_and_failed(api_client: AsyncClient) -> None:
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: _FakeGraph(
        {"final_answer": "", "errors": [], "turn_boundaries": {"errors": 0}}
    )

    response = await api_client.post("/api/v1/agent/chat", json={"message": "你好"})

    assert response.status_code == 200
    assert response.json()["answer"] is None
    assert response.json()["answer_status"] == "failed"


# --- Q6 切片同源：HTTP 的 errors 与 turn_end 的 history_status 一致 -----------


async def test_errors_are_current_turn_slice_matching_turn_end_judgment(
    api_client: AsyncClient,
) -> None:
    """构造"上一轮有错、本轮无错"——任一路径退化成读全量都会红。

    - HTTP 侧：轮 2 响应 errors 必须等于空切片（== []）；
    - turn_end 侧：history[-1].history_status 必须为 ok；
    - 全量 errors 仍非空——证明"干净"来自切片，而不是错误真的不存在。
      两条独立实现若都读全量，会"错得一致"（都非空/都 failed），断言值能咬住它。
    """
    _, graph = _install([text("不是 JSON"), "轮一回答。"] + _clean_turn("轮二回答。"))

    first = await api_client.post("/api/v1/agent/chat", json={"message": "问题一"})
    tid = first.json()["thread_id"]
    assert first.json()["answer_status"] == "failed", "先证明轮 1 真的带错"

    second = await api_client.post(
        "/api/v1/agent/chat", json={"message": "问题二", "thread_id": tid}
    )

    assert second.status_code == 200
    assert second.json()["errors"] == []
    assert second.json()["answer_status"] == "ok"

    snapshot = await graph.aget_state(_thread_cfg(tid))
    assert snapshot.values["errors"], "全量 errors 是审计，必须保留轮 1 的记录"
    assert snapshot.values["history"][-1]["history_status"] == "ok"


# --- 组合根单例：懒缓存 + saver 共享 ------------------------------------------


async def test_graph_provider_is_lazy_singleton_with_shared_saver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两条不变量：提供者两次调用是同一图（lru_cache）；saver 是进程级同一对象。

    用假 Key（SecretStr，构造客户端是纯本地动作，不出网）——本用例只验装配形状，
    不验模型行为。清缓存用 try/finally：假 Key 的图绝不能留在全局缓存里。
    """
    monkeypatch.setattr(
        llm_module,
        "get_settings",
        lambda: config_module.Settings(
            zhipuai_api_key=SecretStr("sk-test-only"),
            zhipuai_api_base="https://example.invalid/v1",
        ),
    )
    llm_module.get_llm.cache_clear()
    deps_module.get_agent_graph.cache_clear()
    try:
        first = deps_module.get_agent_graph()
        second = deps_module.get_agent_graph()

        assert first is second
        assert isinstance(deps_module._agent_saver, MemorySaver)
        assert first.checkpointer is deps_module._agent_saver
    finally:
        llm_module.get_llm.cache_clear()
        deps_module.get_agent_graph.cache_clear()
