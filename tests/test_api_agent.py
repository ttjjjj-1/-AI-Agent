"""Day 11 Step 2：Agent HTTP 端点（POST /api/v1/agent/chat）测试。

全桩（零真机、零网络）。**但"Agent 图这条路径连库也不碰"从 Day 12 1C 起不再成立**：
1C 之前所有脚本的 executor 都不发起工具调用，所以 `ForbiddenSessionFactory`（建会话即炸）
是有效的护栏；1C 之后最后一条用例 `test_http_一轮知识问答真的带上了查库得到的机型` **必须**
经 Tool → Service 查设备档案，它用的是测试库工厂。前面那些不发起工具调用的用例仍然保留
`ForbiddenSessionFactory`——那条护栏对它们依然有意义（证明脚本没有偷偷跑工具）。

覆盖：新会话 / 续会话（记忆过 HTTP 层）、404（含"重启"模拟）、422、503（懒构图）、
200 三态、errors 切片同源（Q6 的"两条路径值一致"）、组合根单例同一性、
1C 的检索装配守卫（AST 扫 app/ 全部构图点 + 并发只建一次索引 + 引用来源可证）。
"""

import ast
import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import build_agent_graph
from app.api import deps as deps_module
from app.api.deps import get_agent_graph
from app.core import config as config_module
from app.core import llm as llm_module
from app.main import app as fastapi_app
from app.rag.types import Chunk
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls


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
    assert set(body) == {
        "thread_id",
        "answer",
        "answer_status",
        "errors",
        "pending_confirmation",
    }
    assert body["pending_confirmation"] is None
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
        # Day 13：chat 路由会读 snapshot.interrupts 判断是否暂停；普通响应为空。
        return SimpleNamespace(values={"sentinel": True}, interrupts=())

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


# --- 1C：检索装配（docs/rag-design.md §14.8 R3） -----------------------------

APP_DIR = Path(deps_module.__file__).resolve().parents[1]


def _graph_call_sites(root: Path) -> list[tuple[str, bool]]:
    """列出 root 下每个 `build_agent_graph(` 调用点：(位置, 有没有传 retriever_provider)。

    扫 AST 而不是文本：文本扫描会把注释与 docstring 里提到的函数名也算进去，而那些地方
    恰恰是最需要写出来解释"为什么没传"的——扫文本会逼着解释性文字越写越含糊。

    返回的是"匹配到的调用点 + 各自的判定"，而不是只返回违规清单：只返回清单时，
    "扫描器一个都没匹配到"和"全都合规"都长成空列表，守卫会假绿。
    """
    sites: list[tuple[str, bool]] = []
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            called = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else getattr(node.func, "attr", None)
            )
            if called != "build_agent_graph":
                continue
            has = any(kw.arg == "retriever_provider" for kw in node.keywords)
            sites.append((f"{path.name}:{node.lineno}", has))
    return sites


def test_生产侧每个构图点都必须装配检索_provider() -> None:
    """`retriever_provider` 有默认值 None，所以漏传不会报错——只能靠这条守卫。

    范围只限 `app/`：tests/ 那 46 个调用点有权不装检索（它们要的是零网络零成本）。
    """
    sites = _graph_call_sites(APP_DIR)
    # 先证明扫描器真的看见了东西，再证明它看见的东西都合规。
    assert {where.split(":")[0] for where, _ in sites} == {"deps.py"}, (
        f"app/ 下的构图点应与预期一致，实际匹配到 {sites}"
    )
    assert [where for where, has in sites if not has] == []


def test_这条装配守卫真的有牙(tmp_path: Path) -> None:
    """守卫自己也要能被证伪，否则"全绿"证明不了任何事。

    喂两段源码进去：缺关键字的必须判 False，带上的必须判 True。
    """
    (tmp_path / "bad.py").write_text(
        "graph = build_agent_graph(llm=x, session_factory=y)\n", encoding="utf-8"
    )
    (tmp_path / "good.py").write_text(
        "graph = build_agent_graph(llm=x, session_factory=y, retriever_provider=p)\n",
        encoding="utf-8",
    )
    assert sorted(_graph_call_sites(tmp_path)) == [("bad.py:1", False), ("good.py:1", True)]


class _CountingEmbedder:
    """记 embed() 被调了几次；带一点 await，让并发请求真的有机会交错。"""

    def __init__(self) -> None:
        self.calls = 0

    @property
    def dimensions(self) -> int:
        return 2

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        await asyncio.sleep(0.01)
        return [[0.1, 0.2] for _ in texts]


async def test_get_retriever_并发首次调用只建一次索引(monkeypatch: pytest.MonkeyPatch) -> None:
    """这条钉的是 asyncio.Lock 存在的全部理由。

    只挂 `@lru_cache` 也能让"顺序调用"只建一次，但它**不阻止并发的首次调用**：两个请求
    同时进来会各编码一遍整份语料，也就是多花一次真实的 API 请求。所以断言写的是并发
    gather，不是连调两次。
    """
    embedder = _CountingEmbedder()
    monkeypatch.setattr(deps_module, "ZhipuEmbedder", lambda **kwargs: embedder)
    monkeypatch.setattr(
        deps_module,
        "load_corpus",
        lambda: SimpleNamespace(
            chunks=[
                Chunk(
                    text="## 一节\n\n内容。", source_file="T.md", doc_title="T",
                    section="1. 一节", device_type=["compressor"], alarm_code=[], synthetic=True,
                ),
                Chunk(
                    text="## 二节\n\n内容。", source_file="T.md", doc_title="T",
                    section="2. 二节", device_type=["compressor"], alarm_code=[], synthetic=True,
                ),
            ],
            over_limit=[],
        ),
    )
    deps_module._retriever = None
    try:
        built = await asyncio.gather(*(deps_module.get_retriever() for _ in range(5)))
    finally:
        deps_module._retriever = None

    assert embedder.calls == 1, f"索引建了 {embedder.calls} 次：并发首次调用没被串行化"
    assert all(item is built[0] for item in built)
    assert built[0].size == 2


# --- 1C：HTTP 冒烟必须能证明"过滤是查库来的"（§14.8 R3 条件②） ----------------


class _OneChunkRetriever:
    """桩检索：返回一条压缩机手册 §2 的块，并把收到的 filters 原样放进返回值。"""

    def __init__(self) -> None:
        self.seen_filters: list[dict] = []

    async def search(self, query: str, top_k: int = 5, filters: Any = None) -> list[Chunk]:
        self.seen_filters.append(dict(filters or {}))
        return [
            Chunk(
                text="## 2. 运行参数规格\n\n排气温度额定 40–60 °C。",
                source_file="A系列压缩机维修手册.md",
                doc_title="A 系列压缩机维修手册",
                section="2. 运行参数规格",
                device_type=["compressor"],
                alarm_code=["ALM-T001"],
                synthetic=True,
            )
        ]


async def test_http_一轮知识问答真的带上了查库得到的机型(
    api_client: AsyncClient,
    api_db: AsyncSession,
    test_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    """不是"200 就算过"：要断言到 `applied_filters` 与 `device_type_source` 这一层。

    这两个字段**不在 HTTP 响应体里**（响应只有四个键，且有一条精确键集合守卫钉着），
    所以形态是"请求照走 HTTP，断言读 checkpoint 里的 state"——同进程才做得到，
    一行 curl 做不到，这就是它必须是一条测试的原因。
    """
    device = await _seed.add_device(api_db, "SMOKE-C1")
    retriever = _OneChunkRetriever()

    async def provider() -> _OneChunkRetriever:
        return retriever

    llm = StubLLM(
        [
            intent_json("knowledge_query", device.id),
            tool_calls(
                ("search_knowledge", {"query": "温度比正常范围高多少", "device_id": device.id})
            ),
            text(""),
            "据《A 系列压缩机维修手册》§2，高出额定上限约 49.68 °C。",
        ]
    )
    graph = build_agent_graph(
        llm=llm,
        session_factory=test_sessionmaker,
        checkpointer=MemorySaver(),
        retriever_provider=provider,
    )
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph

    response = await api_client.post(
        "/api/v1/agent/chat", json={"message": "3 号机的温度比正常范围高多少"}
    )
    assert response.status_code == 200

    snapshot = await graph.aget_state(_thread_cfg(response.json()["thread_id"]))
    entries = snapshot.values.get("tool_inputs", [])
    knowledge = [e for e in entries if e.get("tool") == "search_knowledge"]
    assert [e["status"] for e in knowledge] == ["executed"], f"检索工具没跑成：{entries}"
    result = json.loads(knowledge[0]["result"])
    assert result["applied_filters"] == {"device_type": "compressor"}
    assert result["device_type_source"] == "device_id", (
        "机型必须来自查库而不是模型自报——否则 K-3 那条硬要求实际没被代码接住"
    )
    # 同时确认这条路径确实只把机型交给检索，没有把 device_id 本身当过滤键下推
    assert retriever.seen_filters == [{"device_type": "compressor"}]
