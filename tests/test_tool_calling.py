"""Day 6 Tool Calling 测试：注册表授权、参数校验、回环上限、多步链。

全部用桩 LLM（tests/_llm_stub.py），零网络、零真实扣费。
数据库一律用测试库工厂注入。
"""

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph
from app.agent.nodes import EXECUTED, FAILED, REJECTED
from app.agent.state import MAX_TOOL_ROUNDS, AgentState, new_agent_state
from app.core.enums import DeviceStatus
from app.core.exceptions import DeviceCodeNotFoundError
from app.tools import registry as registry_module
from app.tools.device_tools import (
    DeviceCodeParams,
    DeviceIdParams,
    get_device_by_code_tool,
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
        assert parameters["properties"]
        assert parameters["required"]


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
    """注册表里若出现 risk=high 的条目，executor 必须拒收它。

    现在没有任何高风险工具注册，所以这条只能注入假条目来测分支本身——
    测的是"这道门存在且有效"，不是"我们有高风险工具"。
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
    assert any("属高风险，已拒绝执行" in error for error in out["errors"])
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
