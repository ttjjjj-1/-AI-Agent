"""Day 8 Step 1：`tool_inputs` 条目契约。

N-2（state.py 注释与实现漂移）与 N-3（重建路径五字段全用 .get 默认值）是耦合的：
注释教人写 `args`，代码对缺 `args_raw` 一声不吭。所以这里既锁"缺键必须抛"，
也锁"注释里写的键名与实现逐字一致"——后者不锁住，下次改键名还会再漂一次。
"""

import ast
import re
from pathlib import Path

import pytest

from app.agent import nodes as nodes_module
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
    """五个分支（未注册 / 高风险 / 参数拒 / 执行失败 / 成功）都必须写 status+result。

    少写一个，那条 entry 就没有原因可回喂——D-1 当初就是这么断掉的。
    用 AST 找 entry.update(...) 调用，而不是正则扫文本。
    """
    updates = _entry_update_calls()

    assert len(updates) == 5, f"executor 有 5 个出口分支，实际写 status+result 的有 {len(updates)} 个"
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
