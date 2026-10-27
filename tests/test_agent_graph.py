"""Day 5 图结构测试：条件路由、风险闸门、失败处理、分层守卫。

Day 6 之后 executor 改由模型驱动，工具调用相关的用例移到 tests/test_tool_calling.py；
本文件只保留"图的形状与守卫"这一层，并用最少的工具轮次跑通端到端。
"""

import ast
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agent import graph as graph_module
from app.agent import nodes as nodes_module
from app.agent.graph import build_agent_graph
from app.agent.nodes import (
    TOOL_PERMISSION,
    _parse_device_id,
    _parse_json_object,
    make_analysis_node,
    route_after_executor,
    route_after_intent,
    route_after_planner,
    route_after_risk_check,
)
from app.agent.state import AgentState, new_agent_state
from app.core.enums import DeviceStatus, WorkOrderStatus
from app.core.llm import chat
from app.main import app as fastapi_app
from app.tools.registry import TOOL_SPECS
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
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
    "/api/v1/agent/chat",
    "/api/v1/agent/chat/stream",
    "/api/v1/agent/confirm",
    "/api/v1/agent/cancel",
    "/api/v1/agent/threads/{thread_id}/runs",
    "/api/v1/agent/runs/{run_id}",
}


def intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


# 一轮完整运行需要的脚本：意图 → 要求调工具 → 不再要工具 → 结论
def full_run_script(device_id: int) -> list:
    return [
        intent_json("device_health_summary", device_id),
        tool_calls(("get_device_health_summary", {"device_id": device_id})),
        text(""),
        ANALYSIS_REPLY,
    ]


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


class ForbiddenSessionFactory:
    """被调用即失败：用于证明某条路径确实没碰数据库。"""

    def __call__(self) -> SimpleNamespace:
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


async def test_happy_path_walks_all_stages(graph_db):
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(full_run_script(device_id))

    out = await build_agent_graph(
        llm=llm, session_factory=graph_db, model="glm-test"
    ).ainvoke(new_agent_state("3 号机现在健康吗"))

    assert out["intent"] == "device_health_summary"
    assert out["plan"] == [TOOL_PERMISSION]
    assert out["risk_level"] == "low"
    assert out["tool_calls"] == ["get_device_health_summary"]
    assert out["errors"] == []
    assert out["final_answer"] == ANALYSIS_REPLY
    # 模型被调用 4 次：意图、第一轮工具、第二轮（不再要工具）、结论
    assert len(llm.requests) == 4
    assert "意图识别器" in llm.system_prompt(0)
    assert "可以调用随本消息一起给出的工具" in llm.system_prompt(1)
    assert "结果分析器" in llm.system_prompt(3)


async def test_executor_writes_the_tool_dict_as_json(graph_db):
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(full_run_script(device_id))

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
    llm = StubLLM(full_run_script(device_id))

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(new_agent_state("看健康"))

    assert set(out) == set(AgentState.__annotations__)


# --- Day 9 Step 2：turn_start 每轮入口重置 ----------------------------------


async def test_turn_start_is_the_first_node_after_START(graph_db):
    """拓扑守卫：每个 superstep 的第一个节点必须是 turn_start。

    接线接错（START 仍直连 intent、turn_start 成孤儿）不会报错，只是重置静默失效——
    所以用 astream 真跑一次，看第一个 update 来自哪个节点。
    """
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(full_run_script(device_id))

    first_node = None
    async for chunk in build_agent_graph(
        llm=llm, session_factory=graph_db
    ).astream(new_agent_state("看健康"), stream_mode="updates"):
        first_node = next(iter(chunk))
        break

    assert first_node == "turn_start"


async def test_turn_end_is_the_last_node_before_end(graph_db):
    """拓扑守卫（尾部）：最后一个 superstep 必须来自 turn_end。

    条目入册发生在 analysis 之后；若接错边（比如 END 前丢了 turn_end），历史会静默
    缺尾巴——全量 astream 一遍，看最后一个 update 来自谁。
    """
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(full_run_script(device_id))

    last_node = None
    async for chunk in build_agent_graph(
        llm=llm, session_factory=graph_db
    ).astream(new_agent_state("看健康"), stream_mode="updates"):
        last_node = next(iter(chunk))

    assert last_node == "turn_end"


async def test_turn_start_resets_per_turn_fields_and_keeps_accumulated_ones(graph_db):
    """M-2 探针转回归：带着上一轮的脏值进入第二轮，行为必须与全新一轮一样。

    不重置的实测后果（Step 1 探针）：route_after_risk_check 与 route_after_executor
    都被旧值带偏到 confirm_gate，一个无害提问被判"高风险拦停"。

    划界（Step 2 的授权范围）：只重置 5 个"改变这一轮行为"的字段；errors 等 4 个
    累积字段**明确不动**——继承语义是 Step 3 的 Memory 问题，不是这里漏了。
    """
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(full_run_script(device_id))
    inherited = new_agent_state("看健康") | {
        "user_id": "u-turn-start",
        "intent": "device_control",
        "device_id": 999999,
        "plan": ["device_control"],
        "risk_level": "high",
        "tool_round": 4,
        "approval": {"status": "approved", "tool": "上一轮遗留"},
        "errors": ["上一轮的失败说明"],
    }

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(inherited)

    # 5 个单轮字段：全部被归零后由本轮节点重写，与全新一轮不可区分
    assert out["intent"] == "device_health_summary"
    assert out["device_id"] == device_id
    assert out["plan"] == [TOOL_PERMISSION]
    assert out["risk_level"] == "low"
    assert out["approval"] is None, "上一轮的确认记录不能跨轮继承"
    assert out["user_id"] == "u-turn-start", "user_id 是会话级字段，turn_start 不得重置"
    # 与 test_missing_device_id_no_longer_blocks_execution 同口径：executor 进两次
    assert out["tool_round"] == 2
    assert out["tool_inputs"][0]["round"] == 1
    assert out["final_answer"] == ANALYSIS_REPLY
    # 累积字段不重置：上一轮的 errors 必须原样还在（这条同时防止有人把
    # "重置 5 个字段"顺手扩大成"重置全部字段"）
    assert out["errors"] == ["上一轮的失败说明"]


# --- 条件路由 --------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"intent": "device_health_summary"}, "planner"), ({"intent": None}, "analysis"), ({}, "analysis")],
)
def test_route_after_intent(state: dict, expected: str):
    assert route_after_intent(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"plan": [TOOL_PERMISSION]}, "risk_check"), ({"plan": ["device_control"]}, "risk_check"), ({"plan": []}, "analysis"), ({}, "analysis")],
)
def test_route_after_planner(state: dict, expected: str):
    assert route_after_planner(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [({"risk_level": "high"}, "confirm_gate"), ({"risk_level": "low"}, "executor"), ({}, "executor")],
)
def test_route_after_risk_check(state: dict, expected: str):
    assert route_after_risk_check(state) == expected


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        # 上一轮执行过工具 → 必须回 executor 把结果喂给模型
        ({"tool_round": 1, "tool_inputs": [{"round": 1}], "risk_level": "low"}, "executor"),
        # 本轮没要工具 → 结束
        ({"tool_round": 1, "tool_inputs": [], "risk_level": "low"}, "analysis"),
        # 轮数用满 → 即使还想调也停
        ({"tool_round": 4, "tool_inputs": [{"round": 4}], "risk_level": "low"}, "analysis"),
        # 上一轮的动作发生在更早的轮次 → 不算"本轮有动作"
        ({"tool_round": 2, "tool_inputs": [{"round": 1}], "risk_level": "low"}, "analysis"),
        # 风险优先于回环
        ({"tool_round": 1, "tool_inputs": [{"round": 1}], "risk_level": "high"}, "confirm_gate"),
    ],
)
def test_route_after_executor(state: dict, expected: str):
    assert route_after_executor(state) == expected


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

    脚本里只放两条响应：如果 executor 真跑了，它会要第三条而 IndexError —— 这本身就是
    "没执行"的证据。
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
    assert len(llm.requests) == 2


async def test_threshold_change_is_also_high_risk():
    llm = StubLLM([intent_json("threshold_change", 3), "需要人工确认"])

    out = await build_agent_graph(llm=llm, session_factory=ForbiddenSessionFactory()).ainvoke(
        new_agent_state("把温度阈值调到 200")
    )

    assert out["risk_level"] == "high"
    assert out["tool_calls"] == []


def test_high_risk_intents_have_no_real_control_tool_and_mock_is_the_only_high_risk_entry():
    """两道独立门：意图级高风险走闸门；工具级高风险有一个**明确标注的模拟**条目。

    工具名故意逐个列举：加一个工具就该逼人回来看一眼。Day 13 按这条测试自己的提醒
    回来看过——`simulated_device_control` 是第一个 `risk="high"` 的注册条目，但它
    只读设备档案、不操作真实设备。意图级 `device_control` 仍然没有真实控制工具；
    这条边界写进 README（D-3/G-6）。
    """
    assert route_after_risk_check({"risk_level": "high"}) == "confirm_gate"
    assert "device_control" in nodes_module.HIGH_RISK_INTENTS
    registered = {spec.name for spec in TOOL_SPECS}
    assert registered == {
        "get_device_health_summary",
        "get_device_by_code",
        "get_device_profile",
        "search_knowledge",
        "simulated_device_control",
        "remember_preference",
        "recall_preference",
        "query_work_order",
    }
    high_risk = {spec.name for spec in TOOL_SPECS if spec.risk == "high"}
    assert high_risk == {"simulated_device_control"}, (
        "工具级高风险闸门应有且只有模拟条目；真实控制工具接入前必须重新裁定"
    )


# --- 参数边界 --------------------------------------------------------------


async def test_missing_device_id_no_longer_blocks_execution(graph_db):
    """Day 6 的语义变更：没有数字 ID 不再被 planner 拒绝。

    Day 5 里 planner 见 device_id 为空就返回空 plan；Day 6 模型可以自己先调
    get_device_by_code 换 ID，所以"缺 ID"不再是拒绝执行的理由。这里锁住新语义：
    plan 是执行许可，risk_check 会被进入。
    """
    device_id = await _seeded_device(graph_db)
    llm = StubLLM(
        [
            intent_json("device_health_summary", None),
            tool_calls(("get_device_health_summary", {"device_id": device_id})),
            text(""),
            "已按 ID 查询",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(
        new_agent_state("A-007 怎么样")
    )

    assert out["intent"] == "device_health_summary"
    assert out["plan"] == [TOOL_PERMISSION]
    assert out["risk_level"] == "low"
    assert out["tool_round"] == 2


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
    llm = StubLLM(
        [
            intent_json("device_health_summary", 999999),
            tool_calls(("get_device_health_summary", {"device_id": 999999})),
            text(""),
            "没取到数据",
        ]
    )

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
    llm = StubLLM(
        [
            intent_json("device_health_summary", 999999),
            tool_calls(("get_device_health_summary", {"device_id": 999999})),
            text(""),
            "x",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=graph_db).ainvoke(new_agent_state("不存在的设备"))

    blob = json.dumps(out, ensure_ascii=False, default=str)
    for leak in ("postgresql", "asyncpg", "5432", "@localhost"):
        assert leak not in blob


# --- LLM 调用边界 ----------------------------------------------------------


async def test_chat_passes_model_and_both_messages():
    llm = StubLLM(["回答"])

    result = await chat(llm, system="你是分析器", user="设备 3", model="glm-4-plus")

    assert result == "回答"
    assert llm.requests[0]["model"] == "glm-4-plus"
    assert [message["role"] for message in llm.requests[0]["messages"]] == ["system", "user"]


async def test_chat_returns_empty_string_when_content_is_not_text():
    """推理模型可能只给 reasoning、content 为 None：统一成空串，由调用方判失败。"""

    def create(**kwargs: object) -> object:
        from openai.types.chat import ChatCompletionMessage

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=ChatCompletionMessage(role="assistant", content=None, tool_calls=None)
                )
            ]
        )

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


def test_nodes_do_not_touch_sdk_response_shapes():
    """SDK 的字段形状只允许出现在 app/core/llm.py。"""
    for name, source in AGENT_SOURCES.items():
        for forbidden in ("choices[0]", ".message", "tool_calls[", "function.arguments"):
            assert forbidden not in source, f"{name} 出现了 {forbidden}"


def test_nodes_do_not_contain_business_rules():
    """节点里不许出现业务口径：统计窗口、状态语义只能有一个来源，就是 Service。"""
    for name, source in AGENT_SOURCES.items():
        assert "timedelta" not in source, name
        assert "LOOKBACK" not in source, name
        assert "DeviceStatus" not in source, name


def test_route_table_is_exactly_as_declared():
    """精确路由表：任何**未申报**的路由出现即红——未来的端点要么进期待集、要么被拦。

    历史两段（git 查得到改动，查不到"这是有意的"，所以留在这）：
    - Day 5/6 原版名 `test_no_http_endpoint_was_added_for_the_agent`：`agent|chat|graph`
      正则 + 精确路径表，防"为了展示效果硬接聊天接口"；
    - Day 11 端点由发起人立项（docs/http-endpoint-design.md §Q8）："不加端点"的决定被
      "加端点"取代，属**决策变更、不是绕过**——期待集加入 POST /api/v1/agent/chat，
      正则删除（它会挡住所有合理命名；精确集合已覆盖它守的东西）。当天加路由时本
      守卫先红过一次（`['/api/v1/agent/chat']`），证明守卫在岗，随后翻新到此形态。
    - Day 13 HITL 按裁定 N-7 B + D-1 H1 新增 confirm / cancel；本守卫再次按设计红过，
      期待集加入两条——不是为了让测试变绿而放宽，而是因为端点本身是裁定的一部分。

    取路径用 app.openapi() 而不是遍历 app.routes：FastAPI 0.142 把 include_router 的
    结果包成 `_IncludedRouter`，遍历 app.routes 过滤 APIRoute 会得到空集合，断言会
    对着空集"绿"，什么都没检查。
    """
    paths = set(fastapi_app.openapi()["paths"])
    assert paths == EXPECTED_ROUTE_PATHS
