"""Day 13 Step 2：Human-in-the-loop（工具级闸门）测试。

全部零真机、零网络；HITL 的核心路径用假 session 工厂 + monkeypatch 的
`device_service.get_device_or_raise`，所以本文件不依赖 PostgreSQL。
需要真实测试库的用例留在各自原文件里，见 Step 2 报告。

覆盖：N-9 框架语义、模拟控制工具契约、未确认不执行/确认后执行、
拒绝/取消/无效凭据、approval_id 绑定 blocked 条目、自动构图开关、
HITL/非 HITL 边集、AST 守卫（interrupt 恰好一处、禁止 aupdate_state、
executor 与 execute_approved 共用 _execute_tool_call）、HTTP pending/confirm/cancel。
"""

import ast
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypedDict

import pytest
from httpx import ASGITransport, AsyncClient
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, ValidationError

from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph, resume_agent
from app.agent.nodes import (
    APPROVAL_APPROVED,
    APPROVAL_CANCELLED,
    APPROVAL_EXECUTED,
    APPROVAL_INVALID,
    APPROVAL_REJECTED,
    BLOCKED,
    EXECUTED,
    _make_approval_id,
    make_hitl_confirm_gate_node,
    route_after_confirm_gate,
    route_after_risk_check_hitl,
)
from app.agent.state import TOOL_INPUT_KEYS, new_agent_state
from app.api.deps import get_agent_graph
from app.main import app as fastapi_app
from app.schemas.agent import AgentChatResponse
from app.tools import control_tools
from app.tools.control_tools import SimulatedControlParams, simulated_device_control_tool
from app.tools.registry import ToolSpec, resolve
from tests._llm_stub import StubLLM, text, tool_calls

APP_DIR = Path(nodes_module.__file__).resolve().parents[1]


# --- 共用夹具/助手 -----------------------------------------------------------


class _FakeSession:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSessionFactory:
    """记录建会话次数；真正执行工具时用它，证明"确认后执行"真的走了工具→Service。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> _FakeSession:
        self.calls += 1
        return _FakeSession()


class ForbiddenSessionFactory:
    """未确认路径要是碰了库，这里会立刻炸——比"计数为 0"更硬。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        raise AssertionError("未确认路径不应创建数据库会话")


@pytest.fixture
def fake_device(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_get_device_or_raise(session: Any, device_id: int) -> SimpleNamespace:
        return SimpleNamespace(
            id=device_id,
            device_code="SIM-001",
            name="模拟压缩机",
        )

    monkeypatch.setattr(
        control_tools.device_service, "get_device_or_raise", fake_get_device_or_raise
    )


def _cfg(thread_id: str = "hitl-thread") -> dict:
    return {"configurable": {"thread_id": thread_id}}


def _intent_json(device_id: int = 3) -> str:
    return json.dumps({"intent": "device_health_summary", "device_id": device_id})


def _device_control_json(device_id: int = 3) -> str:
    return json.dumps({"intent": "device_control", "device_id": device_id})


def _mock_call(device_id: int = 3, action: str = "stop"):
    return tool_calls(("simulated_device_control", {"device_id": device_id, "action": action}))


def _hitl_script(reply: str = "已按人工确认执行模拟停机；未操作真实设备。") -> list:
    return [_intent_json(), _mock_call(), text(reply)]


def _intent_control_script(
    reply: str = "已按人工确认执行模拟停机；未操作真实设备。",
) -> list:
    return [_device_control_json(), _mock_call(), text(reply)]


def _hitl_graph(llm: Any, session_factory: Any):
    return build_agent_graph(
        llm=llm,
        session_factory=session_factory,
        checkpointer=MemorySaver(),
    )


def _blocked_state(args_raw: str = '{"device_id": 3, "action": "stop"}') -> dict:
    return new_agent_state("把 3 号机停机") | {
        "intent": "device_health_summary",
        "risk_level": "high",
        "tool_round": 1,
        "tool_inputs": [
            {
                "round": 1,
                "call_id": "call_x",
                "tool": "simulated_device_control",
                "args_raw": args_raw,
                "status": BLOCKED,
                "result": "等待人工确认，未执行",
            }
        ],
        "turn_boundaries": {"tool_inputs": 0, "observations": 0, "errors": 0},
    }


async def _to_pending(llm: Any, factory: Any) -> tuple[Any, dict, dict]:
    graph = _hitl_graph(llm, factory)
    cfg = _cfg()
    out = await graph.ainvoke(new_agent_state("把 3 号机停机"), cfg)
    snapshot = await graph.aget_state(cfg)
    assert len(snapshot.interrupts) == 1, "第一轮必须恰好暂停在一个工具级闸门上"
    return graph, out, snapshot.interrupts[0].value


# --- N-9：框架语义回归（升级 LangGraph 时先看这里） ---------------------------


class _TinyState(TypedDict, total=False):
    log: list[str]
    stage: str


async def test_n9_aupdate_state_clears_pending_but_resume_still_reaches_gate() -> None:
    """Step 1 的 N-9 证伪固化成回归：pending 只在观测层消失，续跑仍活着。"""
    enters: list[int] = []

    async def gate(state: _TinyState) -> dict:
        enters.append(len(enters) + 1)
        value = interrupt({"type": "hitl", "q": "approve?"})
        return {"log": [f"resumed:{value!r}"], "stage": "gate_done"}

    async def after(state: _TinyState) -> dict:
        return {"log": ["after"], "stage": "after"}

    builder = StateGraph(_TinyState)
    builder.add_node("gate", gate)
    builder.add_node("after", after)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", "after")
    builder.add_edge("after", END)
    graph = builder.compile(checkpointer=MemorySaver())
    cfg = _cfg("n9-default")

    await graph.ainvoke({"log": [], "stage": "start"}, cfg)
    before = await graph.aget_state(cfg)
    assert before.next == ("gate",)
    assert len(before.interrupts) == 1

    await graph.aupdate_state(cfg, {"stage": "patched-by-update"})
    after_update = await graph.aget_state(cfg)
    assert after_update.next == ("gate",), "默认 update 没有把 next 推走"
    assert after_update.interrupts == (), "但 pending 在观测层消失了"

    out = await graph.ainvoke(Command(resume={"approved": True}), cfg)
    assert out["stage"] == "after"
    assert len(enters) == 2, "resume 仍重跑了 gate，说明续跑能力没有被 update 取消"


async def test_n9_as_node_can_forge_gate_completion_and_skip_it() -> None:
    """as_node 把 update 伪装成 gate 完成；resume 值被丢弃，闸门被跳过。"""
    enters: list[int] = []

    async def gate(state: _TinyState) -> dict:
        enters.append(1)
        value = interrupt({"q": "approve?"})
        return {"log": [f"resumed:{value!r}"], "stage": "gate_done"}

    async def after(state: _TinyState) -> dict:
        return {"log": ["after"], "stage": "after"}

    builder = StateGraph(_TinyState)
    builder.add_node("gate", gate)
    builder.add_node("after", after)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", "after")
    builder.add_edge("after", END)
    graph = builder.compile(checkpointer=MemorySaver())
    cfg = _cfg("n9-as-node")

    await graph.ainvoke({"log": [], "stage": "start"}, cfg)
    await graph.aupdate_state(cfg, {"stage": "forged"}, as_node="gate")
    after_update = await graph.aget_state(cfg)
    assert after_update.next == ("after",)
    assert after_update.interrupts == ()

    out = await graph.ainvoke(Command(resume={"approved": False}), cfg)
    assert out["log"] == ["after"]
    assert len(enters) == 1, "gate 只跑过第一次；as_node 让它再也回不来了"


async def test_n9_without_checkpointer_stops_but_cannot_resume() -> None:
    """修正 Step 0 的说法：无 checkpointer 不是"静默继续"，是"停住但不可恢复"。"""
    async def gate(state: _TinyState) -> dict:
        interrupt({"q": "approve?"})
        return {"log": ["should-not-run"], "stage": "gate_done"}

    async def after(state: _TinyState) -> dict:
        return {"log": ["after"], "stage": "after"}

    builder = StateGraph(_TinyState)
    builder.add_node("gate", gate)
    builder.add_node("after", after)
    builder.add_edge(START, "gate")
    builder.add_edge("gate", "after")
    builder.add_edge("after", END)
    graph = builder.compile()

    out = await graph.ainvoke({"log": [], "stage": "start"})
    assert "__interrupt__" in out
    assert out["log"] == [], "节点没有继续往下走"
    assert "after" not in out["stage"]


# --- 模拟控制工具 ------------------------------------------------------------


async def test_simulated_control_tool_contract(fake_device: None) -> None:
    factory = FakeSessionFactory()
    result = await simulated_device_control_tool(
        device_id=3, action="stop", session_factory=factory
    )

    assert result["simulated"] is True
    assert result["dispatched_to_device"] is False
    assert result["device_code"] == "SIM-001"
    assert result["device_name"] == "模拟压缩机"
    assert result["action"] == "stop"
    assert "未向任何真实设备下发指令" in result["note"]
    assert factory.calls == 1
    assert resolve("simulated_device_control") is not None
    assert resolve("simulated_device_control").risk == "high"


def test_simulated_control_params_reject_bad_values() -> None:
    for bad in (
        {"device_id": 0, "action": "stop"},
        {"device_id": 3, "action": "restart"},
    ):
        with pytest.raises(ValidationError):
            SimulatedControlParams.model_validate(bad)


# --- 工具级闸门：未确认 / 批准 / 拒绝 / 取消 / 无效 ---------------------------


async def test_hitl_pauses_before_tool_execution() -> None:
    factory = ForbiddenSessionFactory()
    _, out, pending = await _to_pending(StubLLM(_hitl_script()), factory)

    assert pending["type"] == "high_risk_approval"
    assert pending["tool"] == "simulated_device_control"
    assert pending["args"] == {"device_id": 3, "action": "stop"}
    assert pending["risk"] == "high"
    assert pending["approval_id"] == _make_approval_id(
        "simulated_device_control", pending["call_id"], pending["args_raw"]
    )
    assert factory.calls == 0

    assert out["tool_inputs"][0]["status"] == BLOCKED
    assert out["tool_inputs"][0]["result"] == "等待人工确认，未执行"
    assert out["tool_calls"] == []
    assert out["errors"] == [], "等待确认不是错误；否则批准成功也会被判 failed"
    assert out["history"] == [], "暂停的回合还没入册 history"
    assert "__interrupt__" in out


async def test_hitl_approve_executes_exactly_once(fake_device: None) -> None:
    factory = FakeSessionFactory()
    llm = StubLLM(_hitl_script("已执行模拟停机，未操作真实设备。"))
    graph, out, pending = await _to_pending(llm, factory)
    assert factory.calls == 0

    out = await resume_agent(
        graph,
        _cfg(),
        {
            "approval_id": pending["approval_id"],
            "decision": "approve",
            "operator": "u1",
            "comment": "同意演练",
        },
    )

    snapshot = await graph.aget_state(_cfg())
    assert snapshot.interrupts == ()
    assert factory.calls == 1, "批准后必须真的执行一次模拟工具"
    assert out["approval"]["status"] == APPROVAL_EXECUTED
    assert out["approval"]["decision"] == "approve"
    assert out["approval"]["operator"] == "u1"
    assert out["tool_calls"] == ["simulated_device_control"]
    assert [entry["status"] for entry in out["tool_inputs"]] == [BLOCKED, EXECUTED]
    executed = json.loads(out["tool_inputs"][-1]["result"])
    assert executed["simulated"] is True
    assert executed["device_code"] == "SIM-001"
    assert len(out["history"]) == 1
    assert out["history"][-1]["history_status"] == "ok"
    assert out["final_answer"] == "已执行模拟停机，未操作真实设备。"


async def test_hitl_reject_does_not_execute(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    llm = StubLLM(_hitl_script("人工确认未通过，未执行。"))
    graph, _, pending = await _to_pending(llm, factory)

    out = await resume_agent(
        graph,
        _cfg(),
        {"approval_id": pending["approval_id"], "decision": "reject"},
    )

    assert out["approval"]["status"] == APPROVAL_REJECTED
    assert out["tool_calls"] == []
    assert all(entry["status"] != EXECUTED for entry in out["tool_inputs"])
    assert out["errors"] == [], "拒绝是有效决定，不是执行失败"
    assert len(out["history"]) == 1


async def test_hitl_cancel_does_not_execute(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    llm = StubLLM(_hitl_script("操作已取消，未执行。"))
    graph, _, pending = await _to_pending(llm, factory)

    out = await resume_agent(
        graph,
        _cfg(),
        {"approval_id": pending["approval_id"], "decision": "cancel"},
    )

    assert out["approval"]["status"] == APPROVAL_CANCELLED
    assert out["tool_calls"] == []
    assert out["errors"] == []
    assert len(out["history"]) == 1


async def test_hitl_invalid_approval_id_does_not_execute(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    llm = StubLLM(_hitl_script("确认凭据不匹配，未执行。"))
    graph, _, _ = await _to_pending(llm, factory)

    out = await resume_agent(
        graph,
        _cfg(),
        {"approval_id": "0" * 32, "decision": "approve"},
    )

    assert out["approval"]["status"] == APPROVAL_INVALID
    assert out["tool_calls"] == []
    assert any("不匹配" in error for error in out["errors"])
    assert len(out["history"]) == 1


async def test_hitl_payload_approval_id_comes_from_persisted_blocked_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """人工批准的是 checkpoint 里那条 blocked 调用，不是后来任何来源的 args。

    第二段模拟"别处给出另一组 args_raw"：用它算出的 approval_id 必须被闸门拒绝。
    """
    state = _blocked_state()
    captured: dict[str, Any] = {}

    def fake_interrupt(payload: dict[str, Any]) -> dict[str, Any]:
        captured.update(payload)
        return {"approval_id": payload["approval_id"], "decision": "reject"}

    monkeypatch.setattr(nodes_module, "interrupt", fake_interrupt)
    out = await make_hitl_confirm_gate_node()(state)

    expected = _make_approval_id(
        "simulated_device_control", "call_x", '{"device_id": 3, "action": "stop"}'
    )
    assert captured["approval_id"] == expected
    assert captured["args_raw"] == '{"device_id": 3, "action": "stop"}'
    assert captured["args"] == {"device_id": 3, "action": "stop"}
    assert out["approval"]["args_raw"] == captured["args_raw"]

    other_id = _make_approval_id(
        "simulated_device_control", "call_x", '{"device_id": 4, "action": "start"}'
    )
    assert other_id != expected
    monkeypatch.setattr(
        nodes_module,
        "interrupt",
        lambda payload: {"approval_id": other_id, "decision": "approve"},
    )
    out2 = await make_hitl_confirm_gate_node()(state)
    assert out2["approval"]["status"] == APPROVAL_INVALID
    assert any("不匹配" in error for error in out2["errors"])


async def test_executor_and_approved_executor_emit_same_entry_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """行为测试：两条路径产出的条目键集合必须相同，且都等于六键契约。

    静态 AST 测试只能证明"都调了 _execute_tool_call"；这里真跑两条路径，
    比较 executor 与 execute_approved 产出条目的键集合与值类型。
    """

    class _Params(BaseModel):
        value: int = 1

    async def fake_fn(**kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "value": kwargs.get("value")}

    low = ToolSpec(
        name="shape_low", description="", params_model=_Params, fn=fake_fn, deps=()
    )
    high = ToolSpec(
        name="shape_high",
        description="",
        params_model=_Params,
        fn=fake_fn,
        risk="high",
        deps=(),
    )
    monkeypatch.setattr(
        nodes_module,
        "resolve",
        lambda name: low if name == "shape_low" else high if name == "shape_high" else None,
    )

    executor = nodes_module.make_executor_node(
        StubLLM([tool_calls(("shape_low", {"value": 1}))]),
        "stub-model",
        ForbiddenSessionFactory(),
    )
    executor_out = await executor(
        new_agent_state("q") | {"intent": "device_health_summary", "risk_level": "low"}
    )
    executor_entry = executor_out["tool_inputs"][0]
    assert executor_entry["status"] == EXECUTED

    args_raw = '{"value": 2}'
    approval_id = _make_approval_id("shape_high", "call_shape", args_raw)
    state = new_agent_state("q") | {
        "intent": "device_health_summary",
        "risk_level": "high",
        "tool_round": 1,
        "tool_inputs": [
            {
                "round": 1,
                "call_id": "call_shape",
                "tool": "shape_high",
                "args_raw": args_raw,
                "status": BLOCKED,
                "result": "等待人工确认，未执行",
            }
        ],
        "approval": {
            "approval_id": approval_id,
            "tool": "shape_high",
            "call_id": "call_shape",
            "args_raw": args_raw,
            "decision": "approve",
            "status": APPROVAL_APPROVED,
        },
        "turn_boundaries": {"tool_inputs": 0, "observations": 0, "errors": 0},
    }
    approved_out = await nodes_module.make_execute_approved_node(
        ForbiddenSessionFactory()
    )(state)
    approved_entry = approved_out["tool_inputs"][-1]
    assert approved_entry["status"] == EXECUTED

    assert set(executor_entry) == set(approved_entry) == set(TOOL_INPUT_KEYS)
    assert {key: type(value) for key, value in executor_entry.items()} == {
        key: type(value) for key, value in approved_entry.items()
    }


async def test_hitl_unknown_tool_is_not_approvable() -> None:
    llm = StubLLM(
        [
            _intent_json(),
            tool_calls(("delete_all_devices", {"device_id": 3})),
            text("未注册的工具不会进入确认流程。"),
        ]
    )
    graph = _hitl_graph(llm, ForbiddenSessionFactory())
    out = await graph.ainvoke(new_agent_state("删掉所有设备"), _cfg("hitl-unknown"))

    snapshot = await graph.aget_state(_cfg("hitl-unknown"))
    assert snapshot.interrupts == ()
    assert "模型请求了未注册的工具：delete_all_devices" in out["errors"]
    assert out["tool_calls"] == []
    assert "已被风险检查拦下" in out["observations"][-1]


async def test_hitl_intent_level_high_risk_creates_pending_proposal() -> None:
    """D-3 反转：device_control 现在生成具体提议并暂停，而不是只拦停。"""
    factory = ForbiddenSessionFactory()
    _, out, pending = await _to_pending(StubLLM(_intent_control_script()), factory)

    assert pending["type"] == "high_risk_approval"
    assert pending["tool"] == "simulated_device_control"
    assert pending["args"] == {"device_id": 3, "action": "stop"}
    assert pending["approval_id"] == _make_approval_id(
        "simulated_device_control", pending["call_id"], pending["args_raw"]
    )
    assert out["tool_inputs"][0]["status"] == BLOCKED
    assert out["tool_calls"] == []
    assert out["errors"] == [], "等待确认不是错误；否则批准成功也会被判 failed"
    assert factory.calls == 0, "提议阶段不应碰数据库"


async def test_hitl_intent_level_approve_executes_simulated_control(fake_device: None) -> None:
    factory = FakeSessionFactory()
    llm = StubLLM(_intent_control_script("已按人工确认执行模拟停机，未操作真实设备。"))
    graph, _, pending = await _to_pending(llm, factory)
    assert factory.calls == 0

    out = await resume_agent(
        graph,
        _cfg(),
        {"approval_id": pending["approval_id"], "decision": "approve"},
    )

    snapshot = await graph.aget_state(_cfg())
    assert snapshot.interrupts == ()
    assert factory.calls == 1, "批准后必须真的执行一次模拟工具"
    assert out["approval"]["status"] == APPROVAL_EXECUTED
    assert out["tool_calls"] == ["simulated_device_control"]
    assert [entry["status"] for entry in out["tool_inputs"]] == [BLOCKED, EXECUTED]
    executed = json.loads(out["tool_inputs"][-1]["result"])
    assert executed["simulated"] is True
    assert executed["dispatched_to_device"] is False
    assert len(out["history"]) == 1
    assert out["final_answer"] == "已按人工确认执行模拟停机，未操作真实设备。"


async def test_hitl_intent_level_no_proposal_falls_back_to_gate_note() -> None:
    """无合格提议：fail-closed，只留拦停说明，不产生 pending、不执行工具。"""
    llm = StubLLM(
        [
            _device_control_json(),
            text("无法确定启动还是停止。"),
            text("该请求需要人工确认，但本轮未能形成可执行的提议。"),
        ]
    )
    graph = _hitl_graph(llm, ForbiddenSessionFactory())
    out = await graph.ainvoke(new_agent_state("把 3 号机停机"), _cfg("hitl-intent-fail"))
    snapshot = await graph.aget_state(_cfg("hitl-intent-fail"))

    assert snapshot.interrupts == ()
    assert out["tool_inputs"] == []
    assert out["tool_calls"] == []
    assert "已被风险检查拦下" in out["observations"][-1]
    assert out["final_answer"] == "该请求需要人工确认，但本轮未能形成可执行的提议。"


async def test_hitl_intent_level_proposal_with_other_device_id_is_rejected() -> None:
    """模型不能把设备 ID 换成别的；提案参数必须与 intent 解析出的数字 ID 一致。"""
    llm = StubLLM(
        [
            _device_control_json(3),
            _mock_call(device_id=4),
            text("该请求需要人工确认，但本轮未能形成可执行的提议。"),
        ]
    )
    graph = _hitl_graph(llm, ForbiddenSessionFactory())
    out = await graph.ainvoke(new_agent_state("把 3 号机停机"), _cfg("hitl-intent-mismatch"))
    snapshot = await graph.aget_state(_cfg("hitl-intent-mismatch"))

    assert snapshot.interrupts == ()
    assert out["tool_inputs"] == []
    assert out["tool_calls"] == []


def test_route_after_risk_check_hitl_splits_device_control_and_threshold() -> None:
    assert route_after_risk_check_hitl(
        {"risk_level": "high", "intent": "device_control"}
    ) == "propose_control"
    assert route_after_risk_check_hitl(
        {"risk_level": "high", "intent": "threshold_change"}
    ) == "confirm_gate"
    assert route_after_risk_check_hitl(
        {"risk_level": "low", "intent": "device_health_summary"}
    ) == "executor"
    assert route_after_risk_check_hitl({}) == "executor"


async def test_plain_graph_without_checkpointer_never_interrupts() -> None:
    factory = ForbiddenSessionFactory()
    llm = StubLLM(
        [
            _intent_json(),
            _mock_call(),
            text("没有 HITL 的图仍然只拦停、不暂停。"),
        ]
    )
    graph = build_agent_graph(llm=llm, session_factory=factory)
    out = await graph.ainvoke(new_agent_state("把 3 号机停机"))

    assert "__interrupt__" not in out
    assert out["tool_calls"] == []
    assert out["tool_inputs"][0]["status"] == BLOCKED
    assert "已被风险检查拦下" in out["observations"][-1]
    assert "execute_approved" not in graph.get_graph().nodes


def test_hitl_without_checkpointer_raises_value_error() -> None:
    with pytest.raises(ValueError, match="checkpointer"):
        build_agent_graph(
            llm=StubLLM([]),
            session_factory=ForbiddenSessionFactory(),
            hitl=True,
        )


def test_auto_mode_with_checkpointer_has_execute_approved() -> None:
    graph = _hitl_graph(StubLLM([]), ForbiddenSessionFactory())
    assert "execute_approved" in graph.get_graph().nodes


def test_auto_mode_without_checkpointer_has_no_execute_approved() -> None:
    graph = build_agent_graph(
        llm=StubLLM([]), session_factory=ForbiddenSessionFactory()
    )
    assert "execute_approved" not in graph.get_graph().nodes


# --- 状态机 ------------------------------------------------------------------

_PLAIN_EDGES = {
    ("__start__", "turn_start"),
    ("turn_start", "intent"),
    ("intent", "planner"),
    ("intent", "analysis"),
    ("planner", "risk_check"),
    ("planner", "analysis"),
    ("risk_check", "executor"),
    ("risk_check", "confirm_gate"),
    ("executor", "executor"),
    ("executor", "confirm_gate"),
    ("executor", "analysis"),
    ("confirm_gate", "analysis"),
    ("analysis", "turn_end"),
    ("turn_end", "__end__"),
}

_HITL_EDGES = _PLAIN_EDGES | {
    ("risk_check", "propose_control"),
    ("propose_control", "confirm_gate"),
    ("confirm_gate", "execute_approved"),
    ("execute_approved", "analysis"),
}


def _edges(graph: Any) -> set[tuple[str, str]]:
    return {(edge.source, edge.target) for edge in graph.get_graph().edges}


def test_hitl_and_plain_edge_sets_are_exact() -> None:
    hitl_graph = _hitl_graph(StubLLM([]), ForbiddenSessionFactory())
    plain_graph = build_agent_graph(
        llm=StubLLM([]), session_factory=ForbiddenSessionFactory()
    )

    assert _edges(plain_graph) == _PLAIN_EDGES
    assert _edges(hitl_graph) == _HITL_EDGES


def test_hitl_confirm_gate_only_goes_to_approved_executor_or_analysis() -> None:
    """HITL 版本的重写：不能只补列表，要保留"不能回 executor"的真不变量。"""
    hitl_edges = _edges(_hitl_graph(StubLLM([]), ForbiddenSessionFactory()))

    assert {target for source, target in hitl_edges if source == "confirm_gate"} == {
        "analysis",
        "execute_approved",
    }
    assert ("confirm_gate", "executor") not in hitl_edges
    assert {source for source, target in hitl_edges if target == "execute_approved"} == {
        "confirm_gate"
    }
    assert {target for source, target in hitl_edges if source == "execute_approved"} == {
        "analysis"
    }
    assert ("execute_approved", "executor") not in hitl_edges


def test_route_after_confirm_gate_approve_goes_to_execute_approved() -> None:
    assert route_after_confirm_gate({"approval": {"status": APPROVAL_APPROVED}}) == (
        "execute_approved"
    )


def test_route_after_confirm_gate_reject_and_cancel_go_to_analysis() -> None:
    for status in (APPROVAL_REJECTED, APPROVAL_CANCELLED, APPROVAL_INVALID, None):
        assert route_after_confirm_gate({"approval": {"status": status}}) == "analysis"
    assert route_after_confirm_gate({}) == "analysis"


def test_agent_chat_response_declares_exactly_five_fields() -> None:
    """H1 的响应契约：顶层恰好五项；answer_status 恰好三值（含 pending）。"""
    assert set(AgentChatResponse.model_fields) == {
        "thread_id",
        "answer",
        "answer_status",
        "errors",
        "pending_confirmation",
    }
    from typing import get_args

    assert set(
        get_args(AgentChatResponse.model_fields["answer_status"].annotation)
    ) == {"ok", "failed", "pending_confirmation"}


# --- AST 守卫 ----------------------------------------------------------------


def _calls_named(source: str, name: str) -> list[int]:
    hits: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        called = (
            node.func.id
            if isinstance(node.func, ast.Name)
            else getattr(node.func, "attr", None)
        )
        if called == name:
            hits.append(node.lineno)
    return sorted(hits)


def _update_state_calls(source: str) -> list[int]:
    hits: list[int] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Attribute) and node.func.attr in {
            "aupdate_state",
            "update_state",
        }:
            hits.append(node.lineno)
    return sorted(hits)


def _top_level_function_containing(source: str, lineno: int) -> str:
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            end = node.end_lineno or node.lineno
            if node.lineno <= lineno <= end:
                return node.name
    return "<module>"


def _agent_sources() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(Path(nodes_module.__file__).parent.glob("*.py"))
    }


def test_interrupt_is_exactly_once_and_only_in_hitl_gate() -> None:
    sources = _agent_sources()
    hits = [
        (name, lineno)
        for name, source in sources.items()
        for lineno in _calls_named(source, "interrupt")
    ]

    assert sources, "扫描面不能为空"
    assert len(hits) == 1, f"interrupt() 必须恰好一处，实际 {hits}"
    name, lineno = hits[0]
    assert _top_level_function_containing(sources[name], lineno) == (
        "make_hitl_confirm_gate_node"
    )


def test_interrupt_guard_has_teeth() -> None:
    fake = "async def f():\n    interrupt({'a': 1})\n    interrupt({'b': 2})\n"
    assert _calls_named(fake, "interrupt") == [2, 3]
    assert _top_level_function_containing(fake, 2) == "f"


def test_aupdate_state_is_forbidden_in_app() -> None:
    sources = {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(APP_DIR.rglob("*.py"))
    }
    hits = [
        (name, lineno)
        for name, source in sources.items()
        for lineno in _update_state_calls(source)
    ]

    assert sources, "扫描面不能为空"
    assert {"nodes.py", "graph.py", "agent.py"} <= set(sources), (
        f"扫描面应覆盖 agent 与 HTTP 路由，实际 {sorted(sources)[:10]}"
    )
    assert hits == [], f"app/ 内禁止 update_state / aupdate_state，实际 {hits}"


def test_aupdate_state_guard_has_teeth() -> None:
    fake = (
        "def f(graph, cfg):\n"
        "    graph.aupdate_state(cfg, {'x': 1})\n"
        "    graph.update_state(cfg, {'y': 2}, as_node='gate')\n"
    )
    assert _update_state_calls(fake) == [2, 3]


def test_executor_and_approved_executor_share_the_execution_helper() -> None:
    """只证明两个调用点都指向同一个函数；**不证明产出形状相同**。

    形状由行为测试 `test_executor_and_approved_executor_emit_same_entry_shape` 钉住。
    """
    source = Path(nodes_module.__file__).read_text(encoding="utf-8")
    calls = _calls_named(source, "_execute_tool_call")

    assert len(calls) == 2, f"executor 与 execute_approved 应各调用一次，实际 {calls}"
    containers = {_top_level_function_containing(source, line) for line in calls}
    assert containers == {"make_executor_node", "make_execute_approved_node"}


# --- HTTP --------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clear_agent_graph_override():
    """HTTP 用例会装图；每个用例前后清掉，别把图泄漏给其它测试文件。"""
    fastapi_app.dependency_overrides.clear()
    yield
    fastapi_app.dependency_overrides.clear()


def _install_graph(graph: Any) -> None:
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph


async def test_http_chat_returns_pending_confirmation(fake_device: None) -> None:
    factory = FakeSessionFactory()
    graph = _hitl_graph(StubLLM(_hitl_script()), factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        response = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})

    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "thread_id",
        "answer",
        "answer_status",
        "errors",
        "pending_confirmation",
    }
    assert body["answer"] is None
    assert body["answer_status"] == "pending_confirmation"
    assert body["errors"] == []
    assert set(body["pending_confirmation"]) == {
        "approval_id",
        "tool",
        "args",
        "summary",
    }
    assert body["pending_confirmation"]["tool"] == "simulated_device_control"
    assert factory.calls == 0


async def test_http_chat_with_pending_returns_409_and_keeps_pending(
    fake_device: None,
) -> None:
    factory = ForbiddenSessionFactory()
    llm = StubLLM(_hitl_script())
    graph = _hitl_graph(llm, factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        first = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})
        tid = first.json()["thread_id"]
        second = await client.post(
            "/api/v1/agent/chat",
            json={"message": "先不确认，聊点别的", "thread_id": tid},
        )
        snapshot = await graph.aget_state(_cfg(tid))

    assert second.status_code == 409
    assert second.json()["detail"]["code"] == "confirmation_pending"
    assert second.json()["detail"]["pending_confirmation"]["tool"] == (
        "simulated_device_control"
    )
    assert len(snapshot.interrupts) == 1, "发新消息不能顶掉 pending"
    assert len(llm.requests) == 2, "409 分支不应 invoke 图"


async def test_http_confirm_approve_completes_and_duplicate_returns_409(
    fake_device: None,
) -> None:
    factory = FakeSessionFactory()
    graph = _hitl_graph(StubLLM(_hitl_script("已执行模拟停机。")), factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        chat = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})
        body = chat.json()
        tid = body["thread_id"]
        approval_id = body["pending_confirmation"]["approval_id"]
        confirm = await client.post(
            "/api/v1/agent/confirm",
            json={
                "thread_id": tid,
                "approval_id": approval_id,
                "approved": True,
                "operator": "u1",
                "comment": "同意",
            },
        )
        duplicate = await client.post(
            "/api/v1/agent/confirm",
            json={"thread_id": tid, "approval_id": approval_id, "approved": True},
        )

    assert confirm.status_code == 200
    confirmed = confirm.json()
    assert confirmed["answer_status"] == "ok"
    assert confirmed["answer"] == "已执行模拟停机。"
    assert confirmed["pending_confirmation"] is None
    assert factory.calls == 1
    assert duplicate.status_code == 409


async def test_http_confirm_reject_completes_without_execution(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    graph = _hitl_graph(StubLLM(_hitl_script("人工确认未通过，未执行。")), factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        chat = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})
        body = chat.json()
        response = await client.post(
            "/api/v1/agent/confirm",
            json={
                "thread_id": body["thread_id"],
                "approval_id": body["pending_confirmation"]["approval_id"],
                "approved": False,
            },
        )

    assert response.status_code == 200
    assert response.json()["answer_status"] == "ok"
    assert response.json()["answer"] == "人工确认未通过，未执行。"


async def test_http_cancel_completes_without_execution(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    graph = _hitl_graph(StubLLM(_hitl_script("操作已取消，未执行。")), factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        chat = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})
        body = chat.json()
        response = await client.post(
            "/api/v1/agent/cancel",
            json={
                "thread_id": body["thread_id"],
                "approval_id": body["pending_confirmation"]["approval_id"],
                "reason": "演练取消",
            },
        )

    assert response.status_code == 200
    assert response.json()["answer_status"] == "ok"
    assert response.json()["answer"] == "操作已取消，未执行。"


async def test_http_confirm_without_pending_returns_409(fake_device: None) -> None:
    graph = _hitl_graph(
        StubLLM(
            [
                _intent_json(),
                text(""),
                text("正常回答。"),
            ]
        ),
        ForbiddenSessionFactory(),
    )
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        chat = await client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})
        tid = chat.json()["thread_id"]
        response = await client.post(
            "/api/v1/agent/confirm",
            json={"thread_id": tid, "approval_id": "0" * 32, "approved": True},
        )

    assert response.status_code == 409
    assert "没有待确认" in response.json()["detail"]


async def test_http_confirm_wrong_approval_id_returns_409(fake_device: None) -> None:
    factory = ForbiddenSessionFactory()
    graph = _hitl_graph(StubLLM(_hitl_script()), factory)
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        chat = await client.post("/api/v1/agent/chat", json={"message": "把 3 号机停机"})
        tid = chat.json()["thread_id"]
        response = await client.post(
            "/api/v1/agent/confirm",
            json={"thread_id": tid, "approval_id": "0" * 32, "approved": True},
        )
        snapshot = await graph.aget_state(_cfg(tid))

    assert response.status_code == 409
    assert "不匹配" in response.json()["detail"]
    assert len(snapshot.interrupts) == 1, "凭据不匹配不能让 pending 消失"


async def test_http_pending_does_not_return_stale_final_answer(fake_device: None) -> None:
    graph = _hitl_graph(
        StubLLM(
            [
                _intent_json(),
                text(""),
                text("第一轮答案。"),
                _intent_json(),
                _mock_call(),
                text("第二轮批准后答案。"),
            ]
        ),
        ForbiddenSessionFactory(),
    )
    _install_graph(graph)

    async with AsyncClient(
        transport=ASGITransport(app=fastapi_app), base_url="http://test"
    ) as client:
        first = await client.post("/api/v1/agent/chat", json={"message": "3 号机怎么样"})
        tid = first.json()["thread_id"]
        second = await client.post(
            "/api/v1/agent/chat", json={"message": "把 3 号机停机", "thread_id": tid}
        )

    assert first.json()["answer"] == "第一轮答案。"
    assert second.status_code == 200
    assert second.json()["answer_status"] == "pending_confirmation"
    assert second.json()["answer"] is None, "不能把上一轮的 final_answer 当成这一轮的 pending 响应"
