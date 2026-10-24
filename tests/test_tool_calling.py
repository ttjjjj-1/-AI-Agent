"""Day 6 Tool Calling 测试：注册表授权、参数校验、回环上限、多步链。

全部用桩 LLM（tests/_llm_stub.py），零网络、零真实扣费。
数据库一律用测试库工厂注入。
"""

import ast
import json
import sys
from pathlib import Path
from time import sleep
from types import SimpleNamespace
from typing import Any

import pytest
from httpx import Timeout as HttpxTimeout  # 真 httpx 0.28，用于反向断言"没传错包"
from openai import Timeout as OpenAITimeout  # 收集期取真类：跑起来后 sys.modules["openai"] 会被桩替换
from pydantic import BaseModel, ValidationError

from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph
from app.agent.nodes import EXECUTED, FAILED, REJECTED, _failure_detail
from app.agent.state import MAX_TOOL_ROUNDS, AgentState, new_agent_state
from app.core import llm as llm_module
from app.core.config import Settings
from app.core.enums import DeviceStatus
from app.core.exceptions import DeviceCodeNotFoundError, DeviceNotFoundError
from app.core.llm import ToolCallResult, chat_with_tools, get_llm
from app.tools import registry as registry_module
from app.tools.device_tools import (
    DeviceCodeParams,
    DeviceIdParams,
    get_device_by_code_tool,
    get_device_profile_tool,
)
from app.tools.registry import TOOL_SCHEMAS, TOOL_SPECS, ToolSpec, resolve
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

REGISTERED = {spec.name for spec in TOOL_SPECS}


class CountingSessionFactory:
    """记录被调用次数；真被调用就抛，好让越界尝试留下痕迹而不是静默成功。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> Any:
        self.calls += 1
        raise AssertionError("这条路径不应创建数据库会话")


@pytest.fixture
async def tool_db(test_schema, test_sessionmaker):
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _seeded_device(factory, code: str = "CODE-T-007") -> tuple[int, str]:
    async with factory() as session:
        device = await _seed.add_device(session, code, DeviceStatus.warning)
        await _seed.add_history(session, device.id, temperature=71.5, pressure=2.0)
        return device.id, device.device_code


def _imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


# --- 1. 注册表与 schema ----------------------------------------------------


def test_registry_generates_openai_tool_schemas():
    assert len(TOOL_SCHEMAS) == len(TOOL_SPECS)
    for schema in TOOL_SCHEMAS:
        assert schema["type"] == "function"
        function = schema["function"]
        assert function["name"] in REGISTERED
        assert function["description"]
        parameters = function["parameters"]
        assert parameters["type"] == "object"
        # Day 14 方案 A：`recall_preference()` 是合法的无参数工具（Pydantic 省略
        # properties/required）；其余工具仍必须有模型可见参数与必填参数，防止 schema
        # 退化成"什么都能不填"。
        required = parameters.get("required")
        if function["name"] == "recall_preference":
            assert parameters.get("properties") == {}
            assert required is None or required == []
        else:
            assert parameters["properties"], f"{function['name']} 必须有模型可见参数"
            assert required, f"{function['name']} 必须有必填参数"
            assert set(required or ()) <= set(parameters["properties"])


def test_schema_does_not_leak_internal_docstrings():
    """model_json_schema() 会把类 docstring 塞进 parameters.description。

    那段 docstring 是写给人看的内部说明（讲 Day 5 的边界取舍），发给模型既占上下文
    又可能误导它，所以必须被剥掉。这条用例锁住剥除动作。
    """
    for schema in TOOL_SCHEMAS:
        parameters = schema["function"]["parameters"]
        assert "description" not in parameters
        assert "title" not in parameters


def test_schema_matches_the_real_validator():
    """schema 与真实校验必须同源：schema 说 device_id 是整数且 >=1，校验就得同样拒 0。"""
    health = next(s for s in TOOL_SCHEMAS if s["function"]["name"] == "get_device_health_summary")
    assert health["function"]["parameters"]["properties"]["device_id"]["minimum"] == 1
    with pytest.raises(ValidationError):
        DeviceIdParams.model_validate({"device_id": 0})
    with pytest.raises(ValidationError):
        DeviceIdParams.model_validate({"device_id": "abc"})


def test_registry_is_the_only_authority_table():
    """Day 5 的 TOOL_BY_STEP 必须彻底消失：授权清单只能有一份。"""
    assert not hasattr(nodes_module, "TOOL_BY_STEP")
    assert resolve("get_device_health_summary") is not None
    assert resolve("delete_all_devices") is None


# --- 2. 第二个 Tool --------------------------------------------------------


async def test_get_device_by_code_tool_calls_service_and_returns_dict(tool_db):
    device_id, code = await _seeded_device(tool_db)

    payload = await get_device_by_code_tool(code, session_factory=tool_db)

    assert type(payload) is dict
    assert payload["id"] == device_id
    assert payload["device_code"] == code
    assert payload["status"] == "warning"
    assert not hasattr(payload, "_sa_instance_state")


async def test_get_device_by_code_tool_reports_unknown_code_without_connection_info(tool_db):
    with pytest.raises(DeviceCodeNotFoundError) as exc_info:
        await get_device_by_code_tool("NOPE-404", session_factory=tool_db)
    message = str(exc_info.value)
    assert message == "Device by code not found: NOPE-404"
    for leak in ("postgresql", "asyncpg", "5432", "@"):
        assert leak not in message


# --- 2b. 第三个 Tool：by-id 的档案入口（I-2）--------------------------------
#
# 它存在的理由不是"多一个工具"，而是档案字段原本**只有** get_device_by_code 会返回，
# 于是"设备 7 在哪个车间"没有正规路径。真机上模型是靠把 7 猜成 A-007 答对的。
# 所以下面这几条锁的是：ID 这条路真的通、且返回形状与按编号那条**完全相同**。


async def test_get_device_profile_tool_answers_by_id_without_any_code(tool_db):
    """只给数字 ID 就能取到档案——这条是 I-2 的正面证据。"""
    device_id, _code = await _seeded_device(tool_db)

    payload = await get_device_profile_tool(device_id, session_factory=tool_db)

    assert type(payload) is dict
    assert payload["id"] == device_id
    assert payload["type"] and payload["location"]  # 档案字段确实回来了
    assert not hasattr(payload, "_sa_instance_state")


async def test_get_device_profile_and_by_code_return_the_same_shape(tool_db):
    """两个入口必须同形。

    两份返回各自漂移，早晚变成"按编号能拿到 location、按 ID 拿不到"这类怪事——
    那正是本次要修的缺陷的形状。断言键集合相等，不断言值相等（值是同一条记录）。
    """
    device_id, code = await _seeded_device(tool_db)

    by_id = await get_device_profile_tool(device_id, session_factory=tool_db)
    by_code = await get_device_by_code_tool(code, session_factory=tool_db)

    assert set(by_id) == set(by_code)


async def test_get_device_profile_tool_rejects_unknown_id_without_connection_info(tool_db):
    """查不到时的行为由 Service 决定；异常文本不得带连接信息。"""
    with pytest.raises(DeviceNotFoundError) as exc_info:
        await get_device_profile_tool(9_999_999, session_factory=tool_db)
    message = str(exc_info.value)
    for leak in ("postgresql", "asyncpg", "5432", "@"):
        assert leak not in message


async def test_get_device_profile_is_read_only_and_requires_device_id():
    """注册事实：只读（risk=low）+ 入参与 health summary 同源（DeviceIdParams，≥1）。"""
    spec = resolve("get_device_profile")
    assert spec is not None and spec.risk == "low"
    assert spec.params_model is DeviceIdParams
    with pytest.raises(ValidationError):
        DeviceIdParams.model_validate({"device_id": 0})


async def test_device_code_params_reject_empty_and_oversized():
    DeviceCodeParams.model_validate({"device_code": "A-007"})
    with pytest.raises(ValidationError):
        DeviceCodeParams.model_validate({"device_code": ""})
    with pytest.raises(ValidationError):
        DeviceCodeParams.model_validate({"device_code": "x" * 21})


# --- 3/4. 未授权与高风险工具 ------------------------------------------------


async def test_unknown_tool_is_never_executed():
    """模型点一个不存在的工具：不执行、记 error、判为高风险、走闸门。"""
    factory = CountingSessionFactory()
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 3}),
            tool_calls(("delete_all_devices", {"device_id": 3})),
            "已拒绝执行",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=factory).ainvoke(
        new_agent_state("把数据都清了")
    )

    assert out["tool_calls"] == []
    assert out["risk_level"] == "high"
    assert any("未注册的工具：delete_all_devices" in error for error in out["errors"])
    assert out["tool_inputs"][0]["status"] == "blocked"
    assert any("已被风险检查拦下" in note for note in out["observations"])
    assert factory.calls == 0
    assert out["final_answer"] == "已拒绝执行"


async def test_registered_high_risk_tool_is_blocked(monkeypatch):
    """注册表里出现 risk=high 的条目时，executor 必须拦住、不执行。

    Day 13 起 `simulated_device_control` 是第一个真实的高风险注册条目；这条仍用
    假条目测分支本身（证明这道门存在且不依赖具体工具）。"等待确认"不是失败：
    blocked 条目 + observation 留痕，errors 为空。
    """
    async def never_called(**kwargs: Any) -> dict[str, Any]:  # pragma: no cover
        raise AssertionError("高风险工具不该被调用")

    fake = ToolSpec(
        name="control_device",
        description="停机",
        params_model=DeviceIdParams,
        fn=never_called,
        risk="high",
    )
    monkeypatch.setattr(nodes_module, "resolve", lambda name: fake if name == "control_device" else None)
    factory = CountingSessionFactory()
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 3}),
            tool_calls(("control_device", {"device_id": 3})),
            "需要人工确认",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=factory).ainvoke(new_agent_state("停机"))

    assert out["tool_calls"] == []
    assert out["risk_level"] == "high"
    assert out["tool_inputs"][0]["status"] == "blocked"
    assert out["tool_inputs"][0]["result"] == "等待人工确认，未执行"
    assert any("已暂停等待人工确认" in note for note in out["observations"])
    assert out["errors"] == [], "等待确认不是失败；否则批准成功也会被判 failed"
    assert factory.calls == 0


# --- 5/6. 参数校验与纠正 ----------------------------------------------------


async def test_invalid_arguments_are_rejected_before_touching_the_database():
    factory = CountingSessionFactory()
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 3}),
            tool_calls(("get_device_health_summary", {"device_id": "abc"})),
            tool_calls(("get_device_health_summary", {"device_id": 3})),
            text(""),
            "纠正后完成",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=factory).ainvoke(new_agent_state("看健康"))

    assert out["tool_inputs"][0]["status"] == REJECTED
    assert any("参数不合法" in error for error in out["errors"])
    assert "get_device_health_summary 参数被拒绝，未执行" in out["observations"]
    # 第一次参数错时绝不能已经建过会话；第二轮参数合法了，才真的去建会话
    assert factory.calls == 1
    assert out["tool_inputs"][1]["status"] == FAILED


async def test_rejection_is_fed_back_to_the_model(tool_db):
    """"允许纠正一次"要成立，前提是模型真看得见上一轮被拒的调用和原因。"""
    device_id, _ = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            tool_calls(("get_device_health_summary", {"device_id": "abc"})),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "ok",
        ]
    )

    await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    second_call_messages = llm.requests[2]["messages"]
    assert [message["role"] for message in second_call_messages] == [
        "system",
        "user",
        "assistant",
        "tool",
    ]
    assert second_call_messages[2]["tool_calls"][0]["function"]["name"] == "get_device_health_summary"
    assert "参数不合法" in second_call_messages[3]["content"]


async def test_second_consecutive_rejection_stops_the_loop(tool_db):
    device_id, _ = await _seeded_device(tool_db)
    bad = tool_calls(("get_device_health_summary", {"device_id": "abc"}))
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            bad,
            bad,
            "两次参数都不对，我停了",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    assert out["tool_round"] == 2
    assert all(entry["status"] == REJECTED for entry in out["tool_inputs"])
    assert any("连续两轮（1-2）未成功执行任何工具" in error for error in out["errors"])
    # 意图 + 两轮 executor + 一次分析 = 4 次，没有第三轮
    assert len(llm.requests) == 4


# --- 7. 轮数上限 ------------------------------------------------------------


async def test_max_tool_rounds_caps_the_loop(tool_db):
    device_id, _ = await _seeded_device(tool_db)
    call = tool_calls(("get_device_health_summary", {"device_id": device_id}))
    # 模型每一轮都坚持要再调一次工具，只有上限能停下它
    llm = StubLLM(
        [json.dumps({"intent": "device_health_summary", "device_id": device_id})]
        + [call] * MAX_TOOL_ROUNDS
        + ["已到上限"]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    assert out["tool_round"] == MAX_TOOL_ROUNDS
    assert len(out["tool_calls"]) == MAX_TOOL_ROUNDS
    assert any("已达工具调用轮数上限" in error for error in out["errors"])
    # 意图 + MAX 轮 executor + 分析；没有第 MAX+1 轮
    assert len(llm.requests) == MAX_TOOL_ROUNDS + 2


def test_recursion_limit_is_bound_into_the_graph():
    """LangGraph 1.x 默认 recursion_limit 是 10007，等于不设防；图必须自带兜底。"""
    from app.agent.graph import RECURSION_LIMIT, build_agent_graph as build

    app = build(llm=StubLLM([]), session_factory=CountingSessionFactory())
    assert app.config["recursion_limit"] == RECURSION_LIMIT
    assert RECURSION_LIMIT < 10007
    assert RECURSION_LIMIT > 2 * MAX_TOOL_ROUNDS  # 留了余量，不会掐死正常轮次


# --- 8/9. 审计记录 ----------------------------------------------------------


async def test_tool_inputs_record_the_audit_trail(tool_db):
    device_id, _ = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "ok",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    entry = out["tool_inputs"][0]
    assert entry["round"] == 1
    assert entry["tool"] == "get_device_health_summary"
    assert entry["status"] == EXECUTED
    assert entry["call_id"]  # 回喂协议要求 tool_call_id 必须存在
    # args_raw 保留模型给的原始字符串，不改写
    assert json.loads(entry["args_raw"]) == {"device_id": device_id}
    assert out["tool_calls"] == ["get_device_health_summary"]


async def test_tool_round_increments_once_per_executor_visit(tool_db):
    device_id, code = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": None}),
            tool_calls(("get_device_by_code", {"device_code": code})),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "三步完成",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state("A-007 号机怎么样")
    )

    assert [entry["round"] for entry in out["tool_inputs"]] == [1, 2]
    assert out["tool_round"] == 3


# --- 12/13. 多步链与评测表 --------------------------------------------------


async def test_multi_step_chain_resolves_code_then_health(tool_db):
    """Day 6 真正新增的能力：模型自己先 code→id，再取健康摘要。"""
    device_id, code = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": None}),
            tool_calls(("get_device_by_code", {"device_code": code})),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            f"{code} 处于 warning 状态",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state(f"{code} 怎么样")
    )

    assert out["tool_calls"] == ["get_device_by_code", "get_device_health_summary"]
    first = json.loads(out["observations"][0].split("结果：", 1)[1])
    assert first["id"] == device_id
    second = json.loads(out["observations"][1].split("结果：", 1)[1])
    assert second["device_id"] == device_id
    assert out["errors"] == []
    assert out["final_answer"] == f"{code} 处于 warning 状态"


EVAL_CASES = [
    pytest.param(
        "3 号机健康吗",
        "get_device_health_summary",
        id="health-by-id",
    ),
    pytest.param(
        "A-007 现在怎么样",
        "get_device_by_code",
        id="locate-by-code",
    ),
]


@pytest.mark.parametrize(("question", "expected_tool"), EVAL_CASES)
async def test_eval_cases_verify_system_behavior_only(tool_db, question, expected_tool):
    """给定一次工具调用，系统是否按注册表授权、校验、执行、留痕。

    刻意**不**声称模型选得准：这里的 tool_calls 是脚本喂进去的，不是模型给的。
    模型准确率需要真实调用 + 人工标注，那是另一件事，不混进 pytest 冒充覆盖。
    """
    device_id, code = await _seeded_device(tool_db)
    if expected_tool == "get_device_health_summary":
        call = (expected_tool, {"device_id": device_id})
        expected_args = {"device_id": device_id}
    else:
        call = (expected_tool, {"device_code": code})
        expected_args = {"device_code": code}

    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": None}),
            tool_calls(call),
            text(""),
            "结论",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state(question))

    assert out["tool_calls"] == [expected_tool]
    assert json.loads(out["tool_inputs"][0]["args_raw"]) == expected_args
    assert out["tool_inputs"][0]["status"] == EXECUTED


async def test_alternating_rejection_is_bounded_by_max_rounds_not_by_the_stall_rule(tool_db):
    """记录当前真实语义：停止条件是"**连续**两轮无成功执行"，不是"累计两次失败"。

    Day 6 文档写的是"允许纠正一次"，与实现的判据并不相同——只要中间成功过一次，
    连续计数就被清零。这条用例把行为钉住，免得以后拿文档当规格去读代码。
    """
    device_id, _ = await _seeded_device(tool_db)
    bad = tool_calls(("get_device_health_summary", {"device_id": "abc"}))
    good = tool_calls(("get_device_health_summary", {"device_id": device_id}))
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            bad,    # round1 参数不合法
            good,   # round2 成功 → 连续计数被清零
            bad,    # round3 又不合法：此时 round2 成功过，stall 规则不该触发
            good,   # round4 成功，随后被 MAX_TOOL_ROUNDS 截停
            "到上限了",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state("看健康")
    )

    assert [entry["status"] for entry in out["tool_inputs"]] == [
        REJECTED,
        EXECUTED,
        REJECTED,
        EXECUTED,
    ]
    assert out["tool_round"] == MAX_TOOL_ROUNDS
    assert not any("连续两轮" in error for error in out["errors"]), "交替模式下不应触发 stall 停止"
    assert any("已达工具调用轮数上限" in error for error in out["errors"])
    assert sum("参数不合法" in error for error in out["errors"]) == 2
    # 意图 + 4 轮 executor + 分析：MAX_TOOL_ROUNDS 是唯一真正生效的闸
    assert len(llm.requests) == MAX_TOOL_ROUNDS + 2


# --- Step 4：executor 状态机闭合性 ----------------------------------------

# 非 HITL 图的完整边集。写成"恰好等于"而不是"不包含某条"，是为了让**任何新增边**都
# 必须显式改动这里——回环、旁路、捷径这类问题都属于"多一条边"，宽松断言看不见。
# HITL 图（有 checkpointer）另有 execute_approved 两条边，由 tests/test_hitl.py 钉住。
EXPECTED_EDGES = {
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


def test_state_machine_edges_are_exactly_the_intended_set():
    app = build_agent_graph(llm=StubLLM([]), session_factory=CountingSessionFactory())
    edges = {(edge.source, edge.target) for edge in app.get_graph().edges}
    assert edges == EXPECTED_EDGES


def test_confirm_gate_has_no_way_back_into_the_executor():
    """**非 HITL 图**的闸门之后只能去 analysis：高风险判定后不许再执行。

    这条是结构断言，比"跑一遍看它有没有再调工具"更强——它不看模型行为，
    直接证明图上不存在那条路。Day 13 的 HITL 图另有 `execute_approved`：
    批准后只执行被批准的那一条，然后回 analysis；它仍然没有回 executor 的边，
    由 `tests/test_hitl.py::test_hitl_confirm_gate_only_goes_to_approved_executor_or_analysis`
    单独钉住。
    """
    app = build_agent_graph(llm=StubLLM([]), session_factory=CountingSessionFactory())
    edges = {(edge.source, edge.target) for edge in app.get_graph().edges}
    assert ("confirm_gate", "executor") not in edges
    assert {target for source, target in edges if source == "confirm_gate"} == {"analysis"}


async def test_repeated_unknown_tools_exit_after_a_single_executor_visit():
    """路径 B（连续请求未知工具）：一轮就被风险门踢出循环，不是靠轮数耗尽。

    脚本里故意准备了第 4 个响应；如果 executor 被第二次进入，就会多消耗一次请求，
    len(requests) 就不是 3 —— 这个数就是"没有无限回环"的证据。
    """
    factory = CountingSessionFactory()
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 3}),
            tool_calls(("delete_all_devices", {"device_id": 3})),
            "已拒绝",
            tool_calls(("drop_table", {})),
            "不该被读到",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=factory).ainvoke(
        new_agent_state("删掉所有设备")
    )

    assert out["tool_round"] == 1
    assert out["risk_level"] == "high"
    assert out["tool_calls"] == []
    assert factory.calls == 0
    assert len(llm.requests) == 3
    assert out["final_answer"] == "已拒绝"


async def test_repeated_tool_failures_stop_after_two_rounds(tool_db):
    """路径 D（工具持续抛错）：FAILED 不吞异常、也不无限重试，第 2 轮被 stall 截停。

    和"参数不合法"走的是同一条连续失败判据，但这里是真抛异常——所以必须单独一条：
    异常路径若忘了留痕，回环就会一路跑到 MAX_TOOL_ROUNDS 才停。
    """
    await _seeded_device(tool_db)
    failing = tool_calls(("get_device_health_summary", {"device_id": 999999}))
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 999999}),
            failing,
            failing,
            "两次都失败",
            "不该被读到",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state("看不存在的设备")
    )

    assert [entry["status"] for entry in out["tool_inputs"]] == [FAILED, FAILED]
    assert out["tool_round"] == 2
    assert len(llm.requests) == 4
    assert sum("失败：DeviceNotFoundError" in error for error in out["errors"]) == 2
    assert any("连续两轮（1-2）未成功执行任何工具" in error for error in out["errors"])
    assert out["final_answer"] == "两次都失败"


# --- Step 5 D-1：回喂给模型的失败原因 ---------------------------------------


async def test_rejected_arguments_tell_the_model_which_field_is_wrong(tool_db):
    """参数被拒时必须把**字段名和规则**回喂，只给"ValidationError"模型无从纠正。

    断言的是下一轮请求里那条 tool 消息的内容，不是 state 里的字符串——
    只有真的进了消息，才算闭环。
    """
    device_id, _ = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            tool_calls(("get_device_health_summary", {"device_id": "abc"})),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "纠正后完成",
        ]
    )

    await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    feedback = [m for m in llm.requests[2]["messages"] if m["role"] == "tool"][0]["content"]
    assert feedback.startswith("参数不合法：")
    assert "device_id" in feedback
    assert "Input should be a valid integer" in feedback
    assert "ValidationError" not in feedback, "有字段级原因时不需要再给异常类名"


async def test_failed_tool_tells_the_model_the_exception_type(tool_db):
    """工具真抛错时，回喂内容不能只是"执行失败"四个字。"""
    await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 999999}),
            tool_calls(("get_device_health_summary", {"device_id": 999999})),
            text(""),
            "设备不存在",
        ]
    )

    await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看不存在的设备"))

    feedback = [m for m in llm.requests[2]["messages"] if m["role"] == "tool"][0]["content"]
    assert feedback == "执行失败：DeviceNotFoundError"


async def test_non_validation_failure_never_echoes_exception_text(monkeypatch, tool_db):
    """脱敏边界：非 ValidationError 只给类型名，绝不把 str(exc) 发回模型。

    用一个带假 DSN 的异常来验——这条测的是"分类处理"里另一半边，
    不能因为放开了 pydantic 详情就顺手放开所有异常文本。
    """
    fake_dsn = "postgresql://fake_user:fake_pw@fake-host:5432/fake_db"

    async def exploding_fn(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(fake_dsn)

    boom = ToolSpec(
        name="get_device_health_summary",
        description="x",
        params_model=DeviceIdParams,
        fn=exploding_fn,
    )
    monkeypatch.setattr(nodes_module, "resolve", lambda name: boom if name == boom.name else None)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": 3}),
            tool_calls(("get_device_health_summary", {"device_id": 3})),
            text(""),
            "失败了",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看健康"))

    assert out["tool_inputs"][0]["result"] == "执行失败：RuntimeError"
    assert fake_dsn not in json.dumps(out, ensure_ascii=False, default=str)


def test_failure_detail_caps_field_list_and_drops_input_values():
    """多字段错误只列前 3 条；且绝不出现 pydantic 的 input_value= 片段。"""

    class FiveFields(BaseModel):
        a: int
        b: int
        c: int
        d: int
        e: int

    try:
        FiveFields.model_validate({"a": "x", "b": "x", "c": "x", "d": "x", "e": "x"})
        raise AssertionError("上面的校验应当失败")
    except ValidationError as exc:
        detail = _failure_detail(exc)

    assert detail.count("Input should be a valid integer") == 3
    assert "另有 2 项未列出" in detail
    assert "input_value" not in detail
    assert _failure_detail.__doc__  # 分级理由写在函数文档里，别丢


def test_failure_detail_for_plain_exception_is_type_name_only():
    assert _failure_detail(ZeroDivisionError("boom")) == "ZeroDivisionError"
    assert _failure_detail(DeviceCodeNotFoundError("A-007")) == "DeviceCodeNotFoundError"


# --- Step 2：LLM 时间上界与 latency_ms --------------------------------------


@pytest.fixture(autouse=True)
def clear_llm_cache():
    """get_llm 带 lru_cache，注入不同配置的用例必须从空缓存开始。"""
    get_llm.cache_clear()
    yield
    get_llm.cache_clear()


def test_timeout_and_retry_defaults_are_bounded():
    fields = Settings.model_fields
    assert fields["llm_connect_timeout_s"].default == 5.0
    assert fields["llm_read_timeout_s"].default == 60.0
    assert fields["llm_max_retries"].default == 1
    # 存在的意义就是压过 SDK 默认值，否则这三项配置是装饰品
    assert fields["llm_read_timeout_s"].default < 600
    assert fields["llm_max_retries"].default < 2


@pytest.mark.parametrize("bad", [0, 0.0, -1, -0.5])
def test_timeout_config_rejects_non_positive_values(bad):
    """read=0 在 httpx 语义里是"不设超时"，不是"立刻超时"。

    一个手滑的 0 会把保护反向变成无界等待，所以宁可在启动阶段就拒绝。
    """
    with pytest.raises(ValidationError):
        Settings(llm_read_timeout_s=bad)
    with pytest.raises(ValidationError):
        Settings(llm_connect_timeout_s=bad)


def test_llm_max_retries_allows_zero():
    """retries=0 是合法选择（失败立刻上抛，不静默重试），所以只用 ge=0 不用 gt=0。"""
    assert Settings(llm_max_retries=0).llm_max_retries == 0


def test_get_llm_applies_timeout_and_retries(monkeypatch):
    captured: dict[str, Any] = {}

    class StubClient:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=StubClient))
    monkeypatch.setattr(
        llm_module,
        "get_settings",
        lambda: Settings(
            zhipuai_api_key="fake-key",
            llm_connect_timeout_s=1.5,
            llm_read_timeout_s=7.5,
            llm_max_retries=0,
        ),
    )

    get_llm()

    timeout = captured["timeout"]
    assert (timeout.connect, timeout.read, timeout.write, timeout.pool) == (1.5, 7.5, 7.5, 7.5)
    assert captured["max_retries"] == 0
    assert captured["api_key"] == "fake-key", "SecretStr 必须解包成真值传下去"
    # 必须是 openai 自己认得的那个 Timeout：本环境同时装着 httpx 0.28 与 httpx2 2.13，
    # 传错包的 Timeout 不会报错，只会在真正需要超时的时候静默失效。
    assert isinstance(timeout, OpenAITimeout)
    assert not isinstance(timeout, HttpxTimeout)


async def test_chat_with_tools_reports_latency_ms():
    base = StubLLM([""])

    def create(**kwargs: Any) -> Any:
        sleep(0.03)
        return base.chat.completions.create(**kwargs)

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    result = await chat_with_tools(client, system="s", user="u", tools=TOOL_SCHEMAS, model="m")

    assert isinstance(result.latency_ms, float)
    assert result.latency_ms >= 20.0, "latency 必须真的在计时，而不是恒为 0 的占位字段"


def test_tool_call_result_latency_has_default():
    """带默认值：老的构造点（含桩）不必跟着改。"""
    assert ToolCallResult(content="", tool_calls=()).latency_ms == 0.0


# --- 守卫 ------------------------------------------------------------------


def test_tools_layer_has_no_database_or_sql_access():
    for module in (registry_module, nodes_module):
        modules = _imported_modules(Path(module.__file__).read_text(encoding="utf-8"))
        forbidden = ("app.repositories", "app.models", "app.core.database", "asyncpg")
        assert not [name for name in modules if name.startswith(forbidden)]
    source = Path(nodes_module.__file__).read_text(encoding="utf-8")
    for keyword in ("INSERT ", "SELECT ", "UPDATE ", "DELETE FROM "):
        assert keyword not in source


def test_agent_and_tools_expose_no_http_surface():
    """Day 6 不接聊天接口：Agent 与 Tool 两层里不许出现路由定义。"""
    for module in (registry_module, nodes_module):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "APIRouter" not in source
        assert "FastAPI" not in source


def test_no_llm_construction_below_llm_layer():
    for module in (registry_module, nodes_module):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "get_llm" not in source
        assert "OpenAI(" not in source


def test_state_contract_still_typed_and_framework_free():
    source = Path(nodes_module.__file__).read_text(encoding="utf-8")
    assert "langchain" not in source
    assert set(AgentState.__annotations__) >= {"tool_inputs", "tool_round", "risk_level", "errors"}
    initial = new_agent_state("x")
    assert initial["tool_inputs"] == [] and initial["tool_round"] == 0
    assert initial["tool_inputs"] is not new_agent_state("y")["tool_inputs"]
