"""Day 5 LangGraph 图：条件路由、风险闸门、Tool 失败处理与分层守卫。

真实 LLM 一律不碰：图里的模型客户端由参数注入桩实现，一次网络请求都不发。
数据库用测试库工厂注入，与 Day 4 Tool 层同一套 fail-closed 约定。
"""

import ast
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent import graph as graph_module
from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph
from app.agent.nodes import (
    TOOL_BY_STEP,
    _parse_device_id,
    _parse_json_object,
    make_analysis_node,
    make_executor_node,
    route_after_intent,
    route_after_planner,
    route_after_risk_check,
)
from app.agent.state import AgentState, new_agent_state
from app.core.enums import DeviceStatus, WorkOrderStatus
from app.core.llm import chat
from app.main import app as fastapi_app
from tests import _seed
from tests.conftest import _truncate

ANALYSIS_REPLY = "设备处于 fault 状态，30 天内 1 条告警，1 个未完成工单。"

AGENT_SOURCES = {
    "graph.py": Path(graph_module.__file__).read_text(encoding="utf-8"),
    "nodes.py": Path(nodes_module.__file__).read_text(encoding="utf-8"),
}

EXPECTED_ROUTE_PATHS = {
    "/health",
    "/api/v1/devices",
    "/api/v1/devices/{device_id}",
    "/api/v1/devices/{device_id}/history",
    "/api/v1/devices/{device_id}/health-summary",
}


def intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _imported_modules(source: str) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def _referenced_attributes(source: str) -> set[str]:
    return {
        node.attr for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Attribute)
    }


class StubLLM:
    """实现 `.chat.completions.create` 的桩客户端：按调用顺序返回预设内容。"""

    def __init__(self, replies: list[str]) -> None:
        self.replies = replies
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs: object) -> SimpleNamespace:
        self.calls.append(kwargs)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(message=SimpleNamespace(content=self.replies[len(self.calls) - 1]))
            ]
        )


class ForbiddenSessionFactory:
    """被调用即失败：用于证明某条路径确实没碰数据库。"""

    def __call__(self) -> Callable:
        raise AssertionError("这条路径不应创建数据库会话")


@pytest.fixture
async def graph_db(test_schema, test_sessionmaker):
    """提交型工厂 + 前后清表。

    Tool 自开会话，只能读已 commit 的数据；而这些行会留在测试库里影响后续按精确
    总数断言的用例（init_data 的告警/工单播种见任意已存在行即整体跳过），所以前后
    各清一次四张表。
    """
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _seeded_device(factory) -> int:
    async with factory() as session:
        device = await _seed.add_device(session, "GRAPH-T-003", DeviceStatus.fault)
        await _seed.add_history(session, device.id, temperature=88.0, pressure=3.5)
        await _seed.add_alarm(session, device.id, "E-OVERHEAT")
        await _seed.add_work_order(
            session, device.id, "graph work order", WorkOrderStatus.in_progress
        )
        return device.id


# --- 一轮完整运行 ----------------------------------------------------------


async def test_happy_path_walks_all_four_stages(graph_db):
    device_id = await _seeded_device(graph_db)
    llm = StubLLM([intent_json("device_health_summary", device_id), ANALYSIS_REPLY])

    out = await build_agent_graph(
        llm=llm, session_factory=graph_db, model="glm-test"
    ).ainvoke(new_agent_state("3 号机现在健康吗"))

    assert out["intent"] == "device_health_summary"
    assert out["plan"] == ["get_device_health_summary"]
    assert out["risk_level"] == "low"
    assert out["tool_calls"] == ["get_device_health_summary"]
    assert out["errors"] == []
    assert out["final_answer"] == ANALYSIS_REPLY
    # 只有两个 LLM 调用点：intent 与 analysis，不多不少
    assert [call["model"] for call in llm.calls] == ["glm-test", "glm-test"]
    assert "意图识别器" in llm.calls[0]["messages"][0]["content"]
    assert "结果分析器" in llm.calls[1]["messages"][0]["content"]


async def test_executor_writes_the_tool_dict_as_json(graph_db):
    device_id = await _seeded_device(graph_db)
    llm = StubLLM([intent_json("device_health_summary", device_id), "ok"])

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(
        new_agent_state("看健康")
    )

    payload = json.loads(out["observations"][0].split("结果：", 1)[1])
    assert payload == {
        "device_id": device_id,
        "status": "fault",
        "latest_temperature": 88.0,
        "latest_pressure": 3.5,
        "recent_alarm_count": 1,
        "active_work_order_count": 1,
    }


async def test_state_after_run_contains_only_declared_channels(graph_db):
    """LangGraph 会**静默丢弃**写往未声明通道的数据：节点里把 observations 拼错一个
    字母不会报错，只会丢数据。所以断言跑完的键集合恰好等于 AgentState 声明的集合，
    把这类静默丢失变成可见失败。
    """
    device_id = await _seeded_device(graph_db)
    llm = StubLLM([intent_json("device_health_summary", device_id), "ok"])

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(new_agent_state("看健康"))

    assert set(out) == set(AgentState.__annotations__)


# --- 条件路由 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"intent": "device_health_summary"}, "planner"), ({"intent": None}, "analysis"), ({}, "analysis")],
)
def test_route_after_intent(state: dict, expected: str):
    assert route_after_intent(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"plan": ["get_device_health_summary"]}, "risk_check"), ({"plan": []}, "analysis"), ({}, "analysis")],
)
def test_route_after_planner(state: dict, expected: str):
    assert route_after_planner(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"risk_level": "high"}, "confirm_gate"), ({"risk_level": "low"}, "executor"), ({}, "executor")],
)
def test_route_after_risk_check(state: dict, expected: str):
    assert route_after_risk_check(state) == expected


async def test_unparsable_llm_output_reroutes_to_clarify_path():
    """模型输出不是 JSON 时：不崩、不猜，改道到 analysis 说明失败。"""
    llm = StubLLM(["我直接回答你好了", "没听懂你的问题"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("随便说点")
    )

    assert out["intent"] is None
    assert any("意图识别失败" in error for error in out["errors"])
    assert out["plan"] == []
    assert out["tool_calls"] == []
    assert out["final_answer"] == "没听懂你的问题"


async def test_unauthorized_intent_is_dropped_by_intent_node():
    llm = StubLLM([intent_json("delete_database", 1), "不能做这个"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("把数据库删了")
    )

    assert out["intent"] is None
    assert any("未授权的意图：delete_database" in error for error in out["errors"])


# --- 高风险：Risk Check 在 executor 之前 ------------------------------------


async def test_high_risk_intent_never_reaches_executor():
    """停机请求被分类成 high → 闸门拦停，全程没创建过数据库会话。

    session_factory 用的是"被调用即失败"的桩，配合 tool_calls == [] 双重证明没绕过。
    """
    llm = StubLLM([intent_json("device_control", 3), "该操作需要人工确认"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("把 3 号机停机")
    )

    assert out["risk_level"] == "high"
    assert out["tool_calls"] == []
    assert out["plan"] == ["device_control"]
    assert any("已被风险检查拦下" in note for note in out["observations"])
    assert out["final_answer"] == "该操作需要人工确认"


async def test_threshold_change_is_also_high_risk():
    llm = StubLLM([intent_json("threshold_change", 3), "需要人工确认"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("把温度阈值调到 200")
    )

    assert out["risk_level"] == "high"
    assert out["tool_calls"] == []


def test_high_risk_has_no_path_into_the_tool_table():
    """两道独立防线：路由把高风险带去闸门，工具表里根本没有对应条目。"""
    assert route_after_risk_check({"risk_level": "high"}) == "confirm_gate"
    assert "device_control" in nodes_module.HIGH_RISK_INTENTS
    assert set(TOOL_BY_STEP) == {"get_device_health_summary"}


# --- 参数与授权边界 --------------------------------------------------------


async def test_missing_device_id_stops_before_risk_check():
    llm = StubLLM([intent_json("device_health_summary", None), "请给我数字设备 ID"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("A-007 怎么样")
    )

    assert out["intent"] == "device_health_summary"
    assert out["plan"] == []
    assert any("需要数字 device_id" in error for error in out["errors"])
    assert out["tool_calls"] == []
    # plan 为空 → 根本没进 risk_check
    assert out["risk_level"] is None


async def test_unauthorized_step_is_skipped_by_executor():
    """直接喂 executor 一个高风险步骤：没有已授权工具，只能记 error，不能执行。"""
    executor = make_executor_node(ForbiddenSessionFactory())

    out = await executor(
        new_agent_state("x") | {"intent": "device_control", "device_id": 3, "plan": ["device_control"]}
    )

    assert out["tool_calls"] == []
    assert any("没有已授权的工具" in error for error in out["errors"])


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (7, 7),
        ("7", 7),
        ("  12 ", 12),
        (True, None),
        ("A-007", None),
        ("", None),
        (None, None),
        (7.0, None),
    ],
)
def test_device_id_coercion_accepts_only_int_like_values(raw: object, expected: int | None):
    assert _parse_device_id(raw) == expected


def test_parse_json_object_tolerates_fences_but_not_junk():
    assert _parse_json_object('{"a": 1}') == {"a": 1}
    assert _parse_json_object('```json\n{"a": 1}\n```') == {"a": 1}
    assert _parse_json_object('```\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        _parse_json_object("[1, 2, 3]")
    with pytest.raises(json.JSONDecodeError):
        _parse_json_object("not json at all")


# --- Tool 失败处理 ---------------------------------------------------------


async def test_tool_failure_is_recorded_and_answer_still_produced(graph_db):
    llm = StubLLM([intent_json("device_health_summary", 999999), "没取到数据"])

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(
        new_agent_state("看 999999 号机")
    )

    # 调用发生过就要留痕，失败也一样：审计不能只记成功
    assert out["tool_calls"] == ["get_device_health_summary"]
    assert out["observations"] == ["get_device_health_summary 执行失败"]
    assert any("失败：DeviceNotFoundError" in error for error in out["errors"])
    assert out["final_answer"] == "没取到数据"


async def test_state_never_carries_exception_details(graph_db):
    """state 里只写异常类型名，不写 str(exc)：驱动/SDK 的错误文本可能带连接信息。"""
    llm = StubLLM([intent_json("device_health_summary", 999999), "x"])

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(new_agent_state("不存在的设备"))

    blob = json.dumps(out, ensure_ascii=False, default=str)
    for leak in ("postgresql", "asyncpg", "5432", "@localhost"):
        assert leak not in blob


# --- LLM 调用边界 ----------------------------------------------------------


async def test_chat_passes_model_and_both_messages():
    llm = StubLLM(["回答"])

    result = await chat(llm, system="你是分析器", user="设备 3", model="glm-4-plus")

    assert result == "回答"
    assert llm.calls[0]["model"] == "glm-4-plus"
    assert [message["role"] for message in llm.calls[0]["messages"]] == ["system", "user"]


async def test_chat_returns_empty_string_when_content_is_not_text():
    """推理模型可能只给 reasoning、content 为 None：统一成空串，由调用方判失败。"""

    def create(**kwargs: object) -> SimpleNamespace:
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=None))])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    assert await chat(client, system="s", user="u", model="m") == ""


async def test_analysis_node_falls_back_when_model_returns_nothing():
    """空内容不能变成一条空洞的 final_answer 混在成功里，必须同时留下 errors 痕迹。"""
    analysis = make_analysis_node(StubLLM([""]), "glm-test")

    out = await analysis(new_agent_state("x") | {"observations": ["工具结果"]})

    assert out["final_answer"] == "模型未返回内容，未能给出结论。"
    assert any("模型返回空内容" in error for error in out["errors"])


# --- 分层与硬约束 ----------------------------------------------------------


def test_agent_layer_imports_nothing_below_the_tool_layer():
    modules: set[str] = set()
    attributes: set[str] = set()
    for source in AGENT_SOURCES.values():
        modules.update(_imported_modules(source))
        attributes.update(_referenced_attributes(source))
    forbidden = ("app.repositories", "app.models", "app.core.database", "openai", "asyncpg")
    assert not [module for module in modules if module.startswith(forbidden)]
    assert "execute" not in attributes
    assert "create_async_engine" not in attributes


def test_agent_layer_never_builds_its_own_llm_client():
    """模型客户端只能从参数注入：图里不许出现 get_llm / OpenAI 实例化。

    这条是"测试零出网"的结构性保证——只要节点没有自己拿客户端的途径，注入桩就拦得住
    全部调用。
    """
    for name, source in AGENT_SOURCES.items():
        assert "get_llm" not in source, name
        assert "OpenAI(" not in source, name


def test_nodes_do_not_contain_business_rules():
    """节点里不许出现业务口径：统计窗口、状态语义只能有一个来源，就是 Service。"""
    for name, source in AGENT_SOURCES.items():
        assert "timedelta" not in source, name
        assert "LOOKBACK" not in source, name
        assert "DeviceStatus" not in source, name


def test_no_http_endpoint_was_added_for_the_agent():
    """Day 5 明确"不为展示效果硬接聊天接口"：对外 API 面不许多出 agent/chat/graph。

    取路径用 app.openapi() 而不是遍历 app.routes：FastAPI 0.142 把 include_router 的
    结果包成 `_IncludedRouter`，`app.routes` 里没有平铺的 APIRoute，靠遍历得到的会是
    空集合——那种断言会对着空集"绿"，什么都没检查。
    """
    paths = set(fastapi_app.openapi()["paths"])
    assert not [path for path in paths if re.search(r"agent|chat|graph", path)]
    assert paths == EXPECTED_ROUTE_PATHS
