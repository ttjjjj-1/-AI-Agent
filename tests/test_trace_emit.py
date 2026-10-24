"""B 线：节点侧可观测性打点（零真机、零开发库）。

用 `InMemoryTrace` + `StubLLM` 断言节点发出的 `TraceEvent` 形状：
- 正常一轮（intent + analysis）产生 `llm_call`，桩下 token 为 None；
- executor 产生 `tool_requested` + `tool_executed`；
- D-3 提议路径产生 `tool_gated`（payload source = proposal）；
- `chat_meta` / `chat` 的内容与 token 契约。

数据库一律用 ForbiddenSessionFactory：本文件覆盖的路径都不该建会话。
"""

import json
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel

from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.core.llm import ChatResult, chat, chat_meta
from app.observability.trace_store import InMemoryTrace, TraceEvent, use_trace
from app.tools.registry import ToolSpec
from tests._llm_stub import StubLLM, text, tool_calls

MODEL = "stub-model"


class ForbiddenSessionFactory:
    """被调用即失败：证明这些路径确实没碰数据库。"""

    def __call__(self) -> Any:
        raise AssertionError("这条路径不应创建数据库会话")


def _events(trace: InMemoryTrace, event_type: str) -> list[TraceEvent]:
    return [event for event in trace.events if event.type == event_type]


# --- a) 正常一轮：intent + analysis 各一条 llm_call ---------------------------


async def test_normal_turn_emits_intent_and_analysis_llm_calls() -> None:
    trace = InMemoryTrace()
    llm = StubLLM(["这不是 JSON", "无法解析意图，先给出通用说明。"])

    out = await build_agent_graph(
        llm=llm,
        session_factory=ForbiddenSessionFactory(),
        model=MODEL,
        trace=trace,
    ).ainvoke(new_agent_state("你好"))

    assert out["final_answer"] == "无法解析意图，先给出通用说明。"
    calls = _events(trace, "llm_call")
    assert [event.node for event in calls] == ["intent", "analysis"]

    intent_event, analysis_event = calls
    assert intent_event.payload == {
        "purpose": "intent",
        "model": MODEL,
        "content_chars": len("这不是 JSON"),
    }
    assert analysis_event.payload == {
        "purpose": "analysis",
        "model": MODEL,
        "content_chars": len("无法解析意图，先给出通用说明。"),
    }
    for event in calls:
        assert event.latency_ms is not None and event.latency_ms >= 0
        assert event.prompt_tokens is None, "桩客户端不提供 usage，不能猜 0"
        assert event.completion_tokens is None
        assert event.finish_reason == "stop"


async def test_trace_none_falls_back_to_context_var() -> None:
    """图不传 trace 时，节点必须回落到 use_trace() 绑定的请求级收集器。"""
    trace = InMemoryTrace()
    llm = StubLLM(["这不是 JSON", "通用说明。"])

    with use_trace(trace):
        await build_agent_graph(
            llm=llm,
            session_factory=ForbiddenSessionFactory(),
            model=MODEL,
        ).ainvoke(new_agent_state("你好"))

    assert [event.node for event in _events(trace, "llm_call")] == [
        "intent",
        "analysis",
    ]


# --- b) executor：tool_requested + tool_executed ------------------------------


class _ValueParams(BaseModel):
    value: int = 1


async def test_executor_emits_tool_requested_and_executed(
    monkeypatch,
) -> None:
    async def fake_fn(**kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "value": kwargs.get("value")}

    spec = ToolSpec(
        name="trace_low", description="", params_model=_ValueParams, fn=fake_fn, deps=()
    )
    monkeypatch.setattr(nodes_module, "resolve", lambda name: spec if name == spec.name else None)

    trace = InMemoryTrace()
    executor = nodes_module.make_executor_node(
        StubLLM([tool_calls(("trace_low", {"value": 7}))]),
        MODEL,
        ForbiddenSessionFactory(),
        trace=trace,
    )

    out = await executor(
        new_agent_state("q") | {"intent": "device_health_summary", "risk_level": "low"}
    )

    assert out["tool_inputs"][0]["status"] == nodes_module.EXECUTED
    assert [event.type for event in trace.events] == [
        "llm_call",
        "tool_requested",
        "tool_executed",
    ]

    llm_event, requested, executed = trace.events
    assert llm_event.node == "executor"
    assert llm_event.round == 1
    assert llm_event.payload == {
        "purpose": "tool",
        "model": MODEL,
        "requested_tools": 1,
    }
    assert requested.tool == "trace_low"
    assert requested.round == 1
    assert requested.payload == {"source": "executor"}
    assert executed.node == "executor"
    assert executed.tool == "trace_low"
    assert executed.status == nodes_module.EXECUTED
    assert executed.result_bytes == len(out["tool_inputs"][0]["result"])
    assert executed.payload == {"source": "executor"}


async def test_executor_unknown_tool_emits_gated_unknown_tool(monkeypatch) -> None:
    monkeypatch.setattr(nodes_module, "resolve", lambda name: None)
    trace = InMemoryTrace()
    executor = nodes_module.make_executor_node(
        StubLLM([tool_calls(("delete_all_devices", {"device_id": 3}))]),
        MODEL,
        ForbiddenSessionFactory(),
        trace=trace,
    )

    await executor(
        new_agent_state("q") | {"intent": "device_health_summary", "risk_level": "low"}
    )

    gated = _events(trace, "tool_gated")
    assert len(gated) == 1
    assert gated[0].status == "blocked"
    assert gated[0].tool == "delete_all_devices"
    assert gated[0].payload == {"source": "executor", "reason": "unknown_tool"}
    assert _events(trace, "tool_executed") == []


# --- c) D-3 提议路径：tool_gated（source = proposal） -------------------------


async def test_proposal_path_emits_gated_with_proposal_source() -> None:
    trace = InMemoryTrace()
    llm = StubLLM(
        [
            json.dumps({"intent": "device_control", "device_id": 3}),
            tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
        ]
    )
    graph = build_agent_graph(
        llm=llm,
        session_factory=ForbiddenSessionFactory(),
        model=MODEL,
        checkpointer=MemorySaver(),
        trace=trace,
    )

    await graph.ainvoke(
        new_agent_state("把 3 号机停机"), {"configurable": {"thread_id": "trace-proposal"}}
    )

    proposal_calls = [
        event
        for event in _events(trace, "llm_call")
        if event.node == "propose_control"
    ]
    assert len(proposal_calls) == 1
    assert proposal_calls[0].round == nodes_module.PROPOSAL_ROUND
    assert proposal_calls[0].payload == {
        "purpose": "proposal",
        "model": MODEL,
        "requested_tools": 1,
    }

    requested = [
        event
        for event in _events(trace, "tool_requested")
        if event.payload and event.payload.get("source") == "proposal"
    ]
    gated = _events(trace, "tool_gated")
    assert len(requested) == 1 and len(gated) == 1
    assert requested[0].tool == "simulated_device_control"
    assert gated[0].node == "propose_control"
    assert gated[0].round == nodes_module.PROPOSAL_ROUND
    assert gated[0].tool == "simulated_device_control"
    assert gated[0].call_id == requested[0].call_id
    assert gated[0].status == "blocked"
    assert gated[0].payload == {"source": "proposal"}
    assert _events(trace, "tool_executed") == [], "提议不是执行"


# --- d) chat_meta / chat 的内容与 token 契约 ---------------------------------


async def test_chat_meta_and_chat_return_content_with_none_tokens() -> None:
    llm = StubLLM(["你好", "你好"])

    meta = await chat_meta(llm, system="s", user="u", model="glm-test")

    assert isinstance(meta, ChatResult)
    assert meta.content == "你好"
    assert meta.model == "glm-test"
    assert meta.latency_ms >= 0
    assert meta.prompt_tokens is None
    assert meta.completion_tokens is None
    assert meta.finish_reason == "stop"

    assert await chat(llm, system="s", user="u", model="glm-test") == "你好"
