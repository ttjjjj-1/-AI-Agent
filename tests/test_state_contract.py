"""Day 8 Step 1：`tool_inputs` 条目契约。

N-2（state.py 注释与实现漂移）与 N-3（重建路径五字段全用 .get 默认值）是耦合的：
注释教人写 `args`，代码对缺 `args_raw` 一声不吭。所以这里既锁"缺键必须抛"，
也锁"注释里写的键名与实现逐字一致"——后者不锁住，下次改键名还会再漂一次。
"""

import ast
import inspect
import re
import textwrap
from pathlib import Path
from typing import Annotated, TypedDict

import pytest

from app.agent import nodes as nodes_module
from app.agent import state as state_module
from app.agent.nodes import _restated
from app.agent.prompts import INTENT_SYSTEM_PROMPT
from app.agent.state import TOOL_INPUT_KEYS, AgentState, ToolInputMalformedError, new_agent_state
from app.core.enums import DeviceStatus
from app.tools.registry import TOOL_SPECS
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

_COMPLETE = {
    "round": 1,
    "call_id": "call_a",
    "tool": "get_device_health_summary",
    "args_raw": '{"device_id":3}',
    "status": "executed",
    "result": '{"ok":true}',
}


@pytest.fixture
async def tool_db(test_schema, test_sessionmaker):
    """executor 会真读库，播种要 commit；前后各清一次表，避免残留影响其它文件的总数断言。"""
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


def _entry(**overrides):
    entry = dict(_COMPLETE)
    for key, value in overrides.items():
        if value is None:
            entry.pop(key, None)
        else:
            entry[key] = value
    return entry


def _state_with(*entries):
    return new_agent_state("q") | {"tool_inputs": list(entries)}


# --- N-3：缺键必须抛，不再静默兜底 -----------------------------------------


@pytest.mark.parametrize("missing", sorted(TOOL_INPUT_KEYS))
def test_missing_required_key_raises_instead_of_silently_defaulting(missing: str):
    """五把键任一缺失都必须显式报错。

    修前这里是红的：_turns_from_state 用 .get(key, 默认) 把缺失兜成 0/""，
    于是发给模型的是一个空壳 ToolTurn，看不出任何异常。
    """
    with pytest.raises(ToolInputMalformedError) as exc_info:
        nodes_module._turns_from_state(_state_with(_entry(**{missing: None})))

    message = str(exc_info.value)
    assert missing in message, "错误消息必须点出缺的是哪把键"
    assert "call_a" in message or missing == "call_id", "必须能定位到是哪一条 entry"


def test_entry_using_the_stale_doc_key_name_is_rejected():
    """N-2 与 N-3 的耦合现场：照旧注释写 `args`，实现要的是 `args_raw`。

    修前这条是红的——多余的 `args` 被无视、缺失的 `args_raw` 被兜成空串，
    于是模型收到一个 arguments 为 "" 的调用记录，谁都不报错。
    """
    malformed = {k: v for k, v in _COMPLETE.items() if k != "args_raw"} | {"args": '{"device_id":3}'}

    with pytest.raises(ToolInputMalformedError) as exc_info:
        nodes_module._turns_from_state(_state_with(malformed))

    assert "args_raw" in str(exc_info.value)


def test_empty_string_values_are_still_accepted():
    """边界：本次只补"缺键"，不越界去修 R3/R6 的空值校验。

    Day 7 已明确决定空 call_id / 空 result 保持现状，所以这里必须仍然是绿的——
    它防止下一次有人把"必填校验"顺手扩大成"非空校验"。
    """
    turns = nodes_module._turns_from_state(
        _state_with(_entry(call_id="", result="", args_raw="", status=""))
    )

    assert len(turns) == 1
    assert turns[0].call_id == "" and turns[0].arguments == ""


def test_wellformed_entry_still_reconstructs():
    turns = nodes_module._turns_from_state(
        _state_with(_entry(), _entry(round=2, call_id="call_b"))
    )

    assert [(t.round_no, t.call_id, t.name) for t in turns] == [(1, "call_a", "get_device_health_summary"), (2, "call_b", "get_device_health_summary")]


def test_malformed_entry_index_is_reported():
    """定位信息：第几条坏了要写在消息里，否则 8 条 entry 时无法排障。"""
    with pytest.raises(ToolInputMalformedError) as exc_info:
        nodes_module._turns_from_state(_state_with(_entry(), _entry(tool=None)))

    assert "1" in str(exc_info.value)  # 第二条，索引 1


# --- N-2：注释与实现必须逐字一致 -------------------------------------------


def test_state_docstring_lists_exactly_the_real_keys():
    """锁住 N-2 这类漂移：docstring 里写的键集合必须等于契约声明的键集合。

    不锁这条，下次有人改键名只改代码不改注释，注释就会继续教人写错。
    """
    doc = AgentState.__doc__ or ""
    line = next((l for l in doc.splitlines() if "round" in l and "args_raw" in l), "")
    documented = set(re.findall(r'"(\w+)"', line))

    assert documented == set(TOOL_INPUT_KEYS), (
        f"注释写的是 {sorted(documented)}，契约是 {sorted(TOOL_INPUT_KEYS)}"
    )
    assert "不同序也不同长" in doc, "注释必须说明 tool_inputs 与 tool_calls 不同序"


def _entry_update_calls() -> list[ast.keyword]:
    tree = ast.parse(Path(nodes_module.__file__).read_text(encoding="utf-8"))
    updates = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "update"
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "entry"
        ):
            updates.append({kw.arg for kw in node.keywords})
    return updates


def test_every_branch_records_status_and_result():
    """五个写 status+result 的位置（2 个授权分支 + 3 个共用执行结果分支）。

    Day 13 把"参数拒 / 执行失败 / 成功"三个结果分支抽进了 `_execute_tool_call`，
    供 executor 与 execute_approved 共用；总数仍是 5。少写一个，那条 entry 就没有
    原因可回喂——D-1 当初就是这么断掉的。用 AST 找 entry.update(...)，不扫文本。
    """
    updates = _entry_update_calls()

    assert len(updates) == 5, f"5 个写 status+result 的位置，实际 {len(updates)} 个"
    assert all({"status", "result"} <= keys for keys in updates)


async def test_executor_entry_matches_declared_contract(tool_db):
    """实现侧闭环：真跑一次 executor，产出的条目键集合必须等于 TOOL_INPUT_KEYS。"""
    async with tool_db() as session:
        device = await _seed.add_device(session, "SC-T-001", DeviceStatus.normal)
    executor = nodes_module.make_executor_node(
        StubLLM([tool_calls(("get_device_health_summary", {"device_id": device.id})), text("")]),
        "glm-test",
        tool_db,
    )

    out = await executor(
        new_agent_state("q") | {"intent": "device_health_summary", "risk_level": "low"}
    )

    assert out["tool_calls"] == ["get_device_health_summary"]
    assert [set(entry) for entry in out["tool_inputs"]] == [set(TOOL_INPUT_KEYS)]


def test_intent_prompt_lists_exactly_known_intents():
    """提示词里列出的 intent 名必须与 `KNOWN_INTENTS` 一字不差。

    这是**名字**漂移的守卫：改枚举忘了改文案（或反之）会立刻红。

    它守不住 I-1 那一类问题——I-1 是**措辞覆盖面**窄于工具能力，`device_health_summary`
    这个名字两边都写对了，测试全绿，而真实提问被判 unknown。那只有评测能抓到，
    `evals/cases.yaml` 里的探针 G5 就是这么发现的。别把这条用例当成"意图覆盖已被证明"。
    """
    listed = set(re.findall(r"^- ([a-z_]+)：", INTENT_SYSTEM_PROMPT, flags=re.MULTILINE))
    assert listed == nodes_module.KNOWN_INTENTS


def test_high_risk_intents_are_declared_before_read_only():
    """`device_control` / `threshold_change` 必须在意图枚举里存在。

    理由不是"分类完整"，而是 Risk Check 靠意图拦停：**枚举里没有这个名字，模型就分不出
    来，高风险请求会被判成 unknown 而绕开闸门**——那比分类不准严重得多。
    """
    listed = set(re.findall(r"^- ([a-z_]+)：", INTENT_SYSTEM_PROMPT, flags=re.MULTILINE))
    assert nodes_module.HIGH_RISK_INTENTS <= listed


# --- M-4：一个字段只能有一种追加风格（Day 9 Step 1 的前置决策）--------------
#
# 现状：**手工追加**。节点先 `_restated(state, k)` 把旧值读全，再 `+ [x]` 返回**全量**；
# LangGraph 对无 reducer 的字段是"最后写入者胜"，于是全量覆盖恰好等效于追加。
#
# Day 9 上 checkpointer 或加跨轮字段时，最顺手的写法是"给 list 字段加个 operator.add
# reducer"。但加了 reducer 还返回全量，框架会把"旧值+新值"整批再并进去一次 ——
# **记录静默变两倍，不报错**。所以决策是：
#
#   现有四个 list 字段一律不加 reducer，保持手工追加；将来真要跨轮累加的，
#   另起字段名并按 reducer 风格**只返回增量**。一个字段一种风格。
#
# 双份不是推测，探针实测过：同一个"读旧值 + 返回全量"的节点，字段带 reducer 时得到
# `['旧1', '旧2', '旧1', '旧2', '新']`（5 条），不带 reducer 时得到 3 条。所以这不是风格偏好。
#
# 下面三条用例分别钉：现状（无 reducer）、守卫本身能失败、以及"漏读旧值"能被查出来。

_APPEND_FIELDS = ("tool_calls", "tool_inputs", "observations", "errors")


def _reducer_field_names(typed_dict: type) -> list[str]:
    """列出该 TypedDict 里带 Annotated（reducer）注解的字段名。"""
    import typing

    return [
        name
        for name, hint in typing.get_type_hints(typed_dict, include_extras=True).items()
        if hasattr(hint, "__metadata__")
    ]


def test_history_is_the_only_reducer_field():
    """`history` 是唯一的 reducer 字段——M-4 决策的显式例外（memory-design.md §2.1）。

    四个既有 list 字段仍然无 reducer：哪天其中出现 reducer，说明有人没同时把手工
    追加改成"只返回增量"，那是双份记录的起点。这份白名单就是"一个字段一种风格"的执行点。
    """
    assert _reducer_field_names(AgentState) == ["history"]


def test_reducer_guard_can_fire():
    """守卫必须能失败：拿一个真带 reducer 的 TypedDict 喂它，要报出字段名。

    少了这条，上一条可能只是"检查函数写坏了、永远返回空列表"的假绿。
    """
    class WithReducer(TypedDict):
        notes: Annotated[list[str], lambda old, new: old + new]
        plain: list[str]

    assert _reducer_field_names(WithReducer) == ["notes"]



def _tree(func) -> ast.AST:
    """取函数的 AST。闭包/嵌套函数要先 dedent，否则 ast.parse 会因缩进报错。"""
    return ast.parse(textwrap.dedent(inspect.getsource(func))).body[0]


def _restated_fields(tree: ast.AST) -> set[str]:
    """这棵树上所有 `_restated(state, "<字段>")` 调用涉及的字段名。"""
    fields: set[str] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "_restated"
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            fields.add(node.args[1].value)
    return fields


def _fields_written_without_reading_old(func) -> list[str]:
    """字典字面量里写了四个追加字段之一，但整个函数里没有任何
    `_restated(state, "<字段>")` —— 说明旧值没被读回来，会被整字段静默覆盖。

    它查的是"**有没有读旧值**"这一件事。不查读回来的值有没有真的进到返回值里
    （那需要数据流分析，代价远大于收益）。空列表 `[]` 视为有意的开局重置，不算违规。
    """
    tree = _tree(func)
    read_first = _restated_fields(tree)
    offenders: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        for key, value in zip(node.keys, node.values):
            if not (isinstance(key, ast.Constant) and key.value in _APPEND_FIELDS):
                continue
            if isinstance(value, ast.List) and not value.elts:
                continue  # 有意重置
            if str(key.value) not in read_first:
                offenders.add(str(key.value))
    return sorted(offenders)


_APPENDING_FACTORIES = (
    "make_planner_node",
    "make_propose_control_node",
    "make_executor_node",
    "make_confirm_gate_node",
    "make_hitl_confirm_gate_node",
    "make_execute_approved_node",
)


@pytest.mark.parametrize("factory", _APPENDING_FACTORIES)
def test_appending_nodes_read_old_values_first(factory):
    """写这四个字段的节点都必须先 `_restated` 读旧值。

    Day 5 实测：无 reducer 字段是"最后写入者胜"。漏读旧值不会报错，
    而是**前面几轮的记录整批消失** —— 这类缺陷只能靠结构守卫拦。
    Day 13 起两个 tool_inputs 写入方（executor / execute_approved）都在扫描面里。
    """
    builder = getattr(nodes_module, factory)
    offenders = _fields_written_without_reading_old(builder)
    assert offenders == [], f"{factory} 写了 {offenders} 却没先读旧值"


def test_append_guard_covers_all_tool_inputs_writers():
    """覆盖守卫：三个 tool_inputs 写入方都必须进"只追加"检查，不能只查 executor。"""
    assert {
        "make_propose_control_node",
        "make_executor_node",
        "make_execute_approved_node",
    } <= set(_APPENDING_FACTORIES)


def test_the_old_value_guard_ignores_compliant_nodes():
    """正面对照：一个规规矩矩先读旧值的假节点，必须**不**被报出来。

    少了这条，上一条可能只是因为解析逻辑没识别到任何字段而"全绿"。
    """
    async def compliant_node(state):
        observations = _restated(state, "observations")
        return {"observations": observations + ["新的一条"]}

    assert _fields_written_without_reading_old(compliant_node) == []


def test_the_old_value_guard_can_fire():
    """变异测试：故意写一个"只返回新值、没读旧值"的假节点，守卫必须报出来。"""
    async def sloppy_node(state):
        return {"observations": ["只有这一条"]}

    assert _fields_written_without_reading_old(sloppy_node) == ["observations"]


# --- Day 9 Step 2：turn_start 的重置清单守卫 --------------------------------
#
# 重置逻辑收进图内（选案 B）后，清单的正确性只有一个地方可守：turn_start 的返回键。
# 少一个键 → 该字段静默继承上一轮，症状是 M-2 探针里那种"无害提问被判拦停"；
# 多一个键 → 越权重置，将来某个累积字段会在这里被悄悄清空。
# 所以清单**钉在测试里**：Step 3 每加一个"每轮归零"的新字段，这里必须跟着红一次，
# 逼人同时想清楚"这个字段到底归哪边"。

_TURN_START_FIELDS = {
    "intent",
    "device_id",
    "plan",
    "risk_level",
    "tool_round",
    "approval",
    "long_term_memory",
    "turn_boundaries",
}
# turn_boundaries 不是"归零"而是"每轮重算"（值 = 各列表当时的 len），long_term_memory
# 是"每轮刷新"（从 user_memory 重新读），两者都必须在场；6 个归零字段之外多出这两个，
# 由 Plan C 显式授权——Step 4 / Day 14 两次扩展都按设计让这条守卫红过。


def _returned_dict_keys(func) -> set[str]:
    """函数体内所有 `return {...}` 字面量写出的字符串键。"""
    keys: set[str] = set()
    for node in ast.walk(_tree(func)):
        if isinstance(node, ast.Return) and isinstance(node.value, ast.Dict):
            for key in node.value.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    keys.add(key.value)
    return keys


def test_turn_start_returns_exactly_the_reset_list():
    from app.agent.nodes import make_turn_start_node

    assert _returned_dict_keys(make_turn_start_node) == _TURN_START_FIELDS, (
        "turn_start 的返回键必须恰好等于重置/刷新清单：少一个=静默继承，多一个=越权清空"
    )


def test_turn_start_key_guard_can_fire():
    """变异证明：守卫不是"永远提取到空集合"的假绿——少键、多键都能被原样提取。"""
    def sloppy_factory():
        async def sloppy_turn_start(state):
            return {"intent": None, "plan": [], "observations": []}

        return sloppy_turn_start

    # 相对清单：少 device_id / risk_level / tool_round，多 observations（越权）
    assert _returned_dict_keys(sloppy_factory) == {"intent", "plan", "observations"}


# --- Day 9 Step 4：写入方收口与切片纪律 -------------------------------------

_NODE_FACTORY_NAMES = (
    "make_turn_start_node",
    "make_turn_end_node",
    "make_intent_node",
    "make_planner_node",
    "make_risk_check_node",
    "make_confirm_gate_node",
    "make_hitl_confirm_gate_node",
    "make_propose_control_node",
    "make_executor_node",
    "make_execute_approved_node",
    "make_analysis_node",
)


@pytest.mark.parametrize(
    ("key", "expected_writers"),
    [
        ("turn_boundaries", ["make_turn_start_node"]),
        ("long_term_memory", ["make_turn_start_node"]),
        (
            "tool_inputs",
            [
                "make_propose_control_node",
                "make_executor_node",
                "make_execute_approved_node",
            ],
        ),
        ("history", ["make_turn_end_node"]),
    ],
)
def test_each_shared_channel_has_exactly_its_authorized_writers(
    key: str, expected_writers: list[str]
):
    """边界 / 审计表 / 记忆各只有授权的写入方（AST 扫全工厂的返回字典）。

    Day 13 HITL 让 `tool_inputs` 出现第二个**授权**写入方 execute_approved：它只追加
    人工批准的那一次执行记录。另两个通道仍各一个。多一个未授权写入方 = 多一条静默
    覆盖路径；把清单钉死，漂移会红。
    """
    writers = [
        name for name in _NODE_FACTORY_NAMES if key in _returned_dict_keys(getattr(nodes_module, name))
    ]
    assert writers == expected_writers


def test_writer_guard_covers_approved_executor():
    """覆盖守卫：扫描列表里必须真的有 execute_approved，否则它永远不在检查面里。"""
    assert "make_execute_approved_node" in _NODE_FACTORY_NAMES
    assert "make_hitl_confirm_gate_node" in _NODE_FACTORY_NAMES


_SLICED_LISTS = ("tool_inputs", "observations", "errors")


def _direct_field_reads(source: str, fields: tuple[str, ...]) -> list[str]:
    """直接以字面量字段名读 `fields` 里任一字段的位置（`state.get("x")` / `state["x"]`）。

    收口后这些读取必须全部经助手函数（助手用变量键，天然不在命中里）。命中即说明
    有读者绕过了回合边界 / 窗口——缺口会原样复发的入口。
    """
    hits: list[str] = []
    for func in ast.walk(ast.parse(source)):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(func):
            field: str | None = None
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "state"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and node.args[0].value in fields
            ):
                field = str(node.args[0].value)
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.value, ast.Name)
                and node.value.id == "state"
                and isinstance(node.slice, ast.Constant)
                and node.slice.value in fields
            ):
                field = str(node.slice.value)
            if field is not None:
                hits.append(f"{func.name} -> {field}")
    return sorted(hits)


def _agent_module_sources() -> list[tuple[str, str]]:
    """app/agent/ 下全部模块。守卫扫描面是**整个目录**，不是一份消费者白名单。"""
    root = Path(nodes_module.__file__).parent
    return [(p.name, p.read_text(encoding="utf-8")) for p in sorted(root.glob("*.py"))]


def _read_hits(fields: tuple[str, ...]) -> list[str]:
    return [
        f"{name}:{hit}"
        for name, source in _agent_module_sources()
        for hit in _direct_field_reads(source, fields)
    ]


def test_sliced_lists_are_only_read_through_this_turn():
    """三个切片列表不许被 app/agent/ 任何函数按字面量字段名直读。

    扫描面是整个目录而不是消费者清单：将来新增的模块若直读这三个字段，不需要
    有人"记得来登记"——它会直接红。这是"收口是全部还是部分"的回答。
    """
    assert _read_hits(_SLICED_LISTS) == [], "有读者绕过 this_turn 切片，缺口 1/2 会复发"


def test_history_is_read_only_through_the_window_helper():
    """history 只许 `_history_window` 直读——它是唯一带窗口裁剪的入口。

    消费者自读会带来两种漂移：各自切片（窗口口径漂移）或全量喂提示词（膨胀）。
    这是收口纪律的第二次应用（第一次是 this_turn）。
    """
    assert _read_hits(("history",)) == ["nodes.py:_history_window -> history"]


@pytest.mark.parametrize(
    ("fake", "expected"),
    [
        (
            'def n(state):\n    return state.get("errors", []) + state["observations"]\n',
            ["n -> errors", "n -> observations"],
        ),
        (
            # "自行切片"形态：最内层的 state["history"] 也必须被认出来
            'def m(state):\n    return state["history"][-5:]\n',
            ["m -> history"],
        ),
    ],
)
def test_direct_read_guard_can_fire(fake: str, expected: list[str]):
    """变异证明：字面量直读（含自行切片形态）必须被报出来，否则守卫守的是空气。"""
    assert _direct_field_reads(fake, ("tool_inputs", "observations", "errors", "history")) == expected


# --- Day 11 Step 2：切片助手提升到 state.py（单点实现 + 行为契约） ----------
#
# 端点落地后，"本轮切片"有了第二个生产消费者（HTTP 路由要报本轮 errors）。
# 若路由照抄一份切片逻辑，两份实现迟早漂移——Q6 的"两条路径切片值一致"就
# 只是纸面约定。修法：把助手从 nodes.py 私有提为 state.py 公开（它就是 State
# 逻辑），全项目只有这一份实现。下面的守卫钉两件事：**唯一住处**与**行为契约**。

_SLICE_HELPER_NAMES = {"_this_turn", "_turn_start_index", "this_turn", "turn_start_index"}


def _module_function_names_from_source(source: str) -> set[str]:
    """源码里定义的（含异步）函数名——只看 def，不看 import 进来的名字。"""
    return {
        node.name
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }


def _module_function_names(module) -> set[str]:
    return _module_function_names_from_source(Path(module.__file__).read_text(encoding="utf-8"))


def test_slice_helpers_have_exactly_one_home_state_module():
    """切片助手只能定义在 state.py 一处；nodes.py 不得再自带副本。

    副本 = 第二份实现 = 迟早漂移。这条按"单点实现"的收口纪律走：加了名，
    API 路由与 turn_end 才可能真的同一把刀（docs/http-endpoint-design.md §Q6）。
    """
    from app.agent.state import this_turn, turn_start_index

    assert callable(this_turn) and callable(turn_start_index)
    assert {"this_turn", "turn_start_index"} <= _module_function_names(state_module)
    assert not (_SLICE_HELPER_NAMES & _module_function_names(nodes_module))


def test_slice_helper_guard_can_fire():
    """变异证明：守卫不是"永远提取到空集合"的假绿——def 必须被按名提取。"""
    fake = "def this_turn(state, key):\n    return []\n\nasync def m(state):\n    return {}\n"
    assert _module_function_names_from_source(fake) == {"this_turn", "m"}


def test_this_turn_slices_by_boundary_and_falls_back_to_full_list():
    """行为契约两条：有边界按边界切；缺边界时整列表都属于本轮（单轮语义）。"""
    from app.agent.state import this_turn, turn_start_index

    multi = new_agent_state("q") | {
        "errors": ["旧错", "本轮错"],
        "turn_boundaries": {"tool_inputs": 0, "observations": 0, "errors": 1},
    }
    assert turn_start_index(multi, "errors") == 1
    assert this_turn(multi, "errors") == ["本轮错"]

    bare = {"errors": ["a"]}  # 缺 turn_boundaries 的裸 state：按 0 处理
    assert turn_start_index(bare, "errors") == 0
    assert this_turn(bare, "errors") == ["a"]
