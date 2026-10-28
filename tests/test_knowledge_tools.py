"""1C：知识库检索工具的契约与注入守卫（全桩，零真机）。

对应 docs/rag-design.md §14（四个必答题）与 §14.8（五条裁定）。

三组守卫各防什么，写清楚免得被当成随手加的断言：

- **A 参数契约**：`top_k` 与自由 `filters` **刻意不给模型**。给了 k 让层 1 的 k=5 KPI
  口径不可比；给自由 filters 等于让模型有机会拼出未知键去烧一轮纠错。
- **B 过滤来源**：机型必须由代码查库得到，并且用 `device_type_source` 把"代码查的"
  和"模型猜的"分开——否则验收分不清 K-3 那条硬要求到底有没有被满足。
- **E 注入时机**：provider 只在工具声明需要时才 await。不这样，每一轮"3 号机怎么样"
  都会白付一次 48 块的编码。
"""

import json
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.nodes import EXECUTED, FAILED
from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.core.exceptions import DeviceNotFoundError
from app.rag.retriever import Retriever
from app.rag.types import Chunk
from app.tools import device_tools  # noqa: F401  —— 仅为确认依赖方向不反转
from app.tools.knowledge_tools import KnowledgeSearchParams, search_knowledge_tool
from app.tools.registry import resolve
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

# --------------------------------------------------------------------- 桩检索器


def _chunk(section: str = "2. 运行参数规格") -> Chunk:
    return Chunk(
        text=f"## {section}\n\n排气温度 40–60 °C。",
        source_file="A系列压缩机维修手册.md",
        doc_title="A 系列压缩机维修手册",
        section=section,
        device_type=["compressor"],
        alarm_code=["ALM-T001"],
        synthetic=True,
    )


class RecordingRetriever(Retriever):
    """把每次 search 的入参记下来：过滤条件到底有没有下推，只有这里能作证。"""

    def __init__(self, chunks: list[Chunk] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._chunks = chunks if chunks is not None else [_chunk()]

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filters: Any | None = None,
    ) -> list[Chunk]:
        self.calls.append({"query": query, "top_k": top_k, "filters": dict(filters or {})})
        return list(self._chunks)


class CountingProvider:
    """数自己被 await 了几次——注入时机（E 组）就靠这个数说话。"""

    def __init__(self, retriever: Retriever) -> None:
        self.retriever = retriever
        self.calls = 0

    async def __call__(self) -> Retriever:
        self.calls += 1
        return self.retriever


@pytest.fixture
async def tool_db(
    test_schema: None, test_sessionmaker: async_sessionmaker[AsyncSession]
) -> async_sessionmaker[AsyncSession]:
    """提交型工厂：Tool 自开会话，只能看见已 commit 的数据。"""
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _compressor(session_factory: Any) -> int:
    """_seed.add_device 写死 type="compressor"，这里要的正是它。"""
    async with session_factory() as session:
        device = await _seed.add_device(session, "KT-001")
    return device.id


def _intent(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


# ---------------------------------------------------------------- A：参数契约


def test_模型实际看到的_schema_里只有四个参数() -> None:
    """断言的是 `as_openai_tool()` 的产物，不是 Python 签名——模型只看得见前者。

    `top_k` 在函数签名里有（默认 5），但绝不能出现在 properties 里。
    """
    spec = resolve("search_knowledge")
    assert spec is not None, "search_knowledge 必须注册进唯一授权源"
    properties = spec.as_openai_tool()["function"]["parameters"]["properties"]
    assert set(properties) == {"query", "device_id", "device_type", "alarm_code"}


def test_query_过短或过长都被拒() -> None:
    with pytest.raises(ValidationError):
        KnowledgeSearchParams.model_validate({"query": "温"})
    with pytest.raises(ValidationError):
        KnowledgeSearchParams.model_validate({"query": "温" * 201})


def test_device_type_只认库里那五个值() -> None:
    """取值域与 `DEVICE_TYPES`（scripts/init_data.py）对齐；写错的值必须被拒而不是被忽略。

    未知机型若被放行，`filters` 会把一个不存在的类型下推成"过滤后零候选"，
    表现是"知识库查不到"——错误归因的经典形态（§8.2 K-1）。
    """
    with pytest.raises(ValidationError):
        KnowledgeSearchParams.model_validate({"query": "液压缸的额定温度", "device_type": "hydraulic"})
    for name in ("compressor", "motor", "pump", "valve", "sensor"):
        assert KnowledgeSearchParams.model_validate({"query": "额定温度", "device_type": name}).device_type == name


def test_alarm_code_形状不对就被拒() -> None:
    with pytest.raises(ValidationError):
        KnowledgeSearchParams.model_validate({"query": "告警怎么处理", "alarm_code": "T001"})
    assert (
        KnowledgeSearchParams.model_validate(
            {"query": "告警怎么处理", "alarm_code": "ALM-T001"}
        ).alarm_code
        == "ALM-T001"
    )


# ---------------------------------------------------------------- B：过滤来源


async def test_给了_device_id_就去库里查机型再由代码拼_filters(tool_db) -> None:
    device_id = await _compressor(tool_db)
    retriever = RecordingRetriever()

    out = await search_knowledge_tool(
        query="3 号机的温度比正常范围高多少",
        retriever=retriever,
        session_factory=tool_db,
        device_id=device_id,
    )

    assert retriever.calls[0]["filters"] == {"device_type": "compressor"}
    assert out["applied_filters"] == {"device_type": "compressor"}
    assert out["device_type_source"] == "device_id"


async def test_device_id_赢过模型传来的_device_type(tool_db) -> None:
    """库里是压缩机，模型说是电机——以查出来的为准。

    模型手上的 `device_type` 是从题面读的猜测，`device_id` 才是事实；两者同时给时
    若让猜测赢，K-3（五类机型共用同一套数值）就又被放回提示词那一侧了。
    """
    device_id = await _compressor(tool_db)
    retriever = RecordingRetriever()

    out = await search_knowledge_tool(
        query="3 号机的温度比正常范围高多少",
        retriever=retriever,
        session_factory=tool_db,
        device_id=device_id,
        device_type="motor",
    )

    assert retriever.calls[0]["filters"] == {"device_type": "compressor"}
    assert out["device_type_source"] == "device_id"


async def test_没有_device_id_时按模型给的机型过滤并记来源_model() -> None:
    """题面直接写了机型的问法（层 1 那 59 条里的大多数）：这时机型不是猜的，是读来的。"""
    retriever = RecordingRetriever()

    out = await search_knowledge_tool(
        query="电机的额定温度范围是多少",
        retriever=retriever,
        session_factory=tool_db,
        device_type="motor",
    )

    assert retriever.calls[0]["filters"] == {"device_type": "motor"}
    assert out["device_type_source"] == "model"


async def test_两者都没有时不过滤并如实记来源_none() -> None:
    retriever = RecordingRetriever()

    out = await search_knowledge_tool(
        query="ALM-T001 是什么等级的告警",
        retriever=retriever,
        session_factory=tool_db,
    )

    assert retriever.calls[0]["filters"] == {}
    assert out["applied_filters"] == {}
    assert out["device_type_source"] == "none"


async def test_设备查不到时_fail_closed_检索一次都不许发生(tool_db) -> None:
    """关键不在"抛错"，而在**降级不发生**。

    查不到机型就退化成"不过滤检索"，返回的仍是一批看起来能答问题的块——错误被
    藏进了召回里，比失败难发现得多。
    """
    retriever = RecordingRetriever()

    with pytest.raises(DeviceNotFoundError):
        await search_knowledge_tool(
            query="999 号机的温度比正常范围高多少",
            retriever=retriever,
            session_factory=tool_db,
            device_id=999_999,
        )

    assert retriever.calls == []


async def test_机型与告警码同时下推() -> None:
    retriever = RecordingRetriever()

    await search_knowledge_tool(
        query="压缩机的 ALM-T001 属于哪个等级",
        retriever=retriever,
        session_factory=_UnusedSessionFactory(),
        device_type="compressor",
        alarm_code="ALM-T001",
    )

    assert retriever.calls[0]["filters"] == {"device_type": "compressor", "alarm_code": "ALM-T001"}


class _UnusedSessionFactory:
    """没有 device_id 就不该建会话；建了直接炸。"""

    def __call__(self) -> Any:
        raise AssertionError("不带 device_id 的检索不应创建数据库会话")


# ---------------------------------------------------------------- C：返回契约


async def test_返回的每条结果都自带引用所需的三个字段() -> None:
    """"并给出引用来源"是 §8.1 的验收词，落到这里必须是可断言的字段。"""
    retriever = RecordingRetriever([_chunk()])

    out = await search_knowledge_tool(
        query="压缩机的额定排气温度",
        retriever=retriever,
        session_factory=_UnusedSessionFactory(),
    )

    assert set(out) == {
        "retrieved",
        "applied_filters",
        "device_type_source",
        # Day 22：改写可观测字段（给模型和用户看，不是审计记录）。
        "query_rewrite",
        "results",
        "note",
    }
    assert out["retrieved"] == 1
    item = out["results"][0]
    assert {item["doc_title"], item["source_file"], item["section"]}
    assert item["synthetic"] is True, "合成标记必须透出，最终答案才可能声明来源是合成知识库"


async def test_空召回给出诚实说明而不是静默空列表() -> None:
    retriever = RecordingRetriever([])

    out = await search_knowledge_tool(
        query="液压缸的额定压力是多少",
        retriever=retriever,
        session_factory=_UnusedSessionFactory(),
    )

    assert out["results"] == []
    assert out["retrieved"] == 0
    assert out["note"], "空结果必须自带说明，否则分析节点分不出「没查到」和「没过滤对」"


async def test_top_k_固定为_5_并透传给检索器() -> None:
    retriever = RecordingRetriever()

    await search_knowledge_tool(
        query="压缩机的额定排气温度",
        retriever=retriever,
        session_factory=_UnusedSessionFactory(),
    )

    assert retriever.calls[0]["top_k"] == 5


# ---------------------------------------------------------------- D：注册表


def test_知识库工具是只读的() -> None:
    """只读工具才会被 risk_check 放行；写成 high 会让每个知识问题都撞人工确认。"""
    spec = resolve("search_knowledge")
    assert spec is not None and spec.risk == "low"


def test_既有三个工具的依赖保持默认值不变() -> None:
    """`deps` 的新字段默认 `("session_factory",)`：三个既有工具一行不改，行为也不变。"""
    for name in ("get_device_health_summary", "get_device_by_code", "get_device_profile"):
        spec = resolve(name)
        assert spec is not None
        assert spec.deps == ("session_factory",)


def test_知识库工具声明了_retriever_依赖() -> None:
    """Day 22 起再加 rewriter（组合根装配）与 history（executor 从 State 注入）。"""
    spec = resolve("search_knowledge")
    assert spec is not None
    assert spec.deps == ("session_factory", "retriever", "rewriter", "history")


# ---------------------------------------------------------------- E：注入时机


async def test_只调设备工具时不许_await_retriever_provider(tool_db) -> None:
    """否则每一轮普通设备问答都要先编码 48 块——为没用到的东西付费。"""
    device_id = await _compressor(tool_db)
    provider = CountingProvider(RecordingRetriever())
    llm = StubLLM(
        [
            _intent("device_health_summary", device_id),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "结论：温度正常。",
        ]
    )

    out = await build_agent_graph(
        llm=llm, session_factory=tool_db, retriever_provider=provider
    ).ainvoke(new_agent_state("3 号机怎么样"))

    assert out["tool_inputs"][0]["status"] == EXECUTED
    assert provider.calls == 0


async def test_调知识库工具时才_await_provider_且只一次(tool_db) -> None:
    provider = CountingProvider(RecordingRetriever())
    llm = StubLLM(
        [
            _intent("knowledge_query", None),
            tool_calls(("search_knowledge", {"query": "压缩机的额定排气温度范围"})),
            text(""),
            "额定范围是 40–60 °C。",
        ]
    )

    out = await build_agent_graph(
        llm=llm, session_factory=tool_db, retriever_provider=provider
    ).ainvoke(new_agent_state("压缩机额定温度是多少"))

    assert out["tool_inputs"][0]["status"] == EXECUTED
    assert provider.calls == 1


async def test_provider_缺失时记_FAILED_而不是空结果冒充查无(tool_db) -> None:
    """这条钉的是 §14.8 R3 的整个前提：provider 可以给默认值，但缺失必须**看得见**。

    若缺装配时返回 `results: []`，分析节点会说"知识库中未找到"——一句听起来合理的
    假话，而真实原因是组合根忘传。FAILED 才是可归因的形态。
    """
    llm = StubLLM(
        [
            _intent("knowledge_query", None),
            tool_calls(("search_knowledge", {"query": "压缩机的额定排气温度范围"})),
            text(""),
            "没查到。",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state("压缩机额定温度是多少")
    )

    assert out["tool_inputs"][0]["status"] == FAILED
    assert any("search_knowledge 失败" in error for error in out["errors"])
    assert "search_knowledge 执行失败" in out["observations"]


# ---------------------------------------------------------------- F：Day 22 Query Rewrite


class _StubRewriter:
    """记录调用次数，返回固定改写结果——工具只关心「用哪条 query 去检索」。"""

    def __init__(self, rewritten: str = "3 号机 排气温度 正常范围") -> None:
        self.rewritten = rewritten
        self.calls: list[tuple[str, Any]] = []

    async def rewrite(self, query: str, history: Any):
        from app.rag.rewrite import QueryRewrite

        self.calls.append((query, list(history or [])))
        return QueryRewrite(
            original=query, rewritten=self.rewritten, skipped=False, reason=None
        )


async def test_tool_returns_query_rewrite_and_searches_with_rewritten_query(tool_db):
    device_id = await _compressor(tool_db)
    retriever = RecordingRetriever()
    rewriter = _StubRewriter()
    history = [{"user_input": "3 号机的温度是多少？", "final_answer": "109.68。", "history_status": "ok"}]

    payload = await search_knowledge_tool(
        "比正常范围高多少？",
        retriever,
        tool_db,
        device_id=device_id,
        rewriter=rewriter,
        history=history,
    )

    assert payload["query_rewrite"] == {
        "original": "比正常范围高多少？",
        "rewritten": "3 号机 排气温度 正常范围",
        "skipped": False,
        "reason": None,
    }
    assert retriever.calls[0]["query"] == "3 号机 排气温度 正常范围", "检索必须用改写后的 query"
    assert rewriter.calls[0][0] == "比正常范围高多少？"
    assert rewriter.calls[0][1] == history, "工具必须把 history 原样交给改写器"


async def test_tool_without_rewriter_uses_original_query_and_says_why(tool_db):
    device_id = await _compressor(tool_db)
    retriever = RecordingRetriever()

    payload = await search_knowledge_tool(
        "比正常范围高多少？", retriever, tool_db, device_id=device_id
    )

    assert payload["query_rewrite"] == {
        "original": "比正常范围高多少？",
        "rewritten": "比正常范围高多少？",
        "skipped": True,
        "reason": "rewriter_unconfigured",
    }
    assert retriever.calls[0]["query"] == "比正常范围高多少？"


async def test_executor_injects_state_history_and_rewriter(monkeypatch):
    """装配链路的静态事实：state["history"] 与图级 rewriter 都要到得了工具。

    用一条只声明了这两个依赖的假工具来验——比盯真检索链路更直接，
    漏接任何一条都会在这里变成 KeyError/None。
    """
    from pydantic import BaseModel

    from app.agent import nodes as nodes_module
    from app.tools.registry import ToolSpec

    class _NoParams(BaseModel):
        pass

    seen: dict[str, Any] = {}

    async def fake_fn(history: Any, rewriter: Any) -> dict[str, Any]:
        seen["history"] = history
        seen["rewriter"] = rewriter
        return {"ok": True}

    spec = ToolSpec(name="rewrite_probe", description="", params_model=_NoParams, fn=fake_fn, deps=("history", "rewriter"))
    monkeypatch.setattr(nodes_module, "resolve", lambda name: spec if name == spec.name else None)

    history = [{"user_input": "3 号机的温度是多少？", "final_answer": "109.68。", "history_status": "ok"}]
    marker = object()
    executor = nodes_module.make_executor_node(
        StubLLM([tool_calls(("rewrite_probe", {})), text("")]),
        "m",
        ForbiddenSessionFactory(),
        rewriter=marker,
    )
    await executor(new_agent_state("比正常范围高多少？") | {"intent": "knowledge_query", "history": history})

    assert seen["history"] == history
    assert seen["rewriter"] is marker


class ForbiddenSessionFactory:
    def __call__(self) -> None:
        raise AssertionError("这条用例不该碰数据库")
