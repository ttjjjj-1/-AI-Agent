"""Day 7 Step 0：复现"单轮多工具调用"的消息重建缺陷。

协议要求：同一轮里模型发起的 N 个 tool_calls 必须是
    1 条 assistant 消息（内含 N 个 tool_calls） + N 条 tool 消息（按 tool_call_id 配对）
而 Day 6 的 _to_tool_messages() 是"每个 ToolTurn 单独一条 assistant 消息 + 一条 tool
消息"。模型每轮只发一个调用时两者恰好等价，所以 Day 6 的真机冒烟没暴露它。

本文件通过公开的 chat_with_tools() 断言，不钉私有函数名。
"""

import json

import pytest

from app.agent.graph import build_agent_graph
from app.agent.nodes import EXECUTED
from app.agent.state import new_agent_state
from app.core.enums import DeviceStatus
from app.core.llm import ToolTurn, chat_with_tools
from app.tools.device_tools import get_device_by_code_tool, get_device_health_summary_tool
from app.tools.registry import TOOL_SCHEMAS
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

pytestmark = pytest.mark.filterwarnings("ignore::UserWarning")


@pytest.fixture
async def tool_db(test_schema, test_sessionmaker):
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _seeded_device(factory) -> int:
    async with factory() as session:
        device = await _seed.add_device(session, "RECON-T-007", DeviceStatus.warning)
        await _seed.add_history(session, device.id, temperature=70.0, pressure=2.0)
        return device.id


def _turn(call_id: str, name: str, args: dict, round_no: int = 1) -> ToolTurn:
    return ToolTurn(
        round_no=round_no,
        call_id=call_id,
        name=name,
        arguments=json.dumps(args, ensure_ascii=False),
        result=json.dumps({"ok": True, "tool": name}, ensure_ascii=False),
    )


async def test_two_calls_in_one_round_share_one_assistant_message():
    """一轮两个调用：必须是 1 条 assistant + 2 条 tool，而不是 2 组 assistant/tool。"""
    llm = StubLLM([""])
    turns = [
        _turn("call_a", "get_device_by_code", {"device_code": "A-007"}),
        _turn("call_b", "get_device_health_summary", {"device_id": 7}),
    ]

    await chat_with_tools(llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=turns)

    messages = llm.requests[0]["messages"]
    assert [message["role"] for message in messages] == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
    ]
    assistant = messages[2]
    assert len(assistant["tool_calls"]) == 2, "同一轮的两个调用必须挂在同一条 assistant 消息上"
    assert [call["id"] for call in assistant["tool_calls"]] == ["call_a", "call_b"]
    assert [message["tool_call_id"] for message in messages[3:]] == ["call_a", "call_b"]
    assert all(call["type"] == "function" for call in assistant["tool_calls"])


async def test_calls_from_different_rounds_use_separate_assistant_messages():
    """反向守卫：不能为了合并把所有轮次塞进一条 assistant 消息。"""
    llm = StubLLM([""])
    turns = [
        _turn("call_a", "get_device_by_code", {"device_code": "A-007"}, round_no=1),
        _turn("call_b", "get_device_health_summary", {"device_id": 7}, round_no=2),
    ]

    await chat_with_tools(llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=turns)

    messages = llm.requests[0]["messages"]
    assistants = [m for m in messages if m["role"] == "assistant"]
    assert len(assistants) == 2
    assert [len(a["tool_calls"]) for a in assistants] == [1, 1]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["call_a", "call_b"]


async def test_single_call_round_still_works():
    """Day 6 已经跑通的路径不能被这次修复弄坏。"""
    llm = StubLLM([""])
    turns = [_turn("call_a", "get_device_by_code", {"device_code": "A-007"})]

    await chat_with_tools(llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=turns)

    messages = llm.requests[0]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "tool"]
    assert len(messages[2]["tool_calls"]) == 1


async def test_graph_records_two_calls_with_the_same_round(tool_db):
    """端到端：模型一轮要两个工具，两轮记录里的 round 必须相同，
    否则消息重建根本无从判断"同一轮"。"""
    device_id = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            tool_calls(
                ("get_device_health_summary", {"device_id": device_id}),
                ("get_device_by_code", {"device_code": "RECON-T-007"}),
            ),
            text(""),
            "两个工具都拿到了",
        ]
    )

    out = await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(
        new_agent_state("A 组那台机器怎么样")
    )

    assert out["tool_calls"] == ["get_device_health_summary", "get_device_by_code"]
    assert all(entry["status"] == EXECUTED for entry in out["tool_inputs"])
    assert [entry["round"] for entry in out["tool_inputs"]] == [1, 1]
    assert out["tool_round"] == 2


async def test_second_graph_round_sees_one_assistant_message_with_two_calls(tool_db):
    """最关键的一条：第二轮请求里，模型必须看见"上一轮一次要了两个工具、
    两个结果分别是什么"。当前实现会拆成两条 assistant 消息，协议不合法。"""
    device_id = await _seeded_device(tool_db)
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": device_id}),
            tool_calls(
                ("get_device_health_summary", {"device_id": device_id}),
                ("get_device_by_code", {"device_code": "RECON-T-007"}),
            ),
            text(""),
            "结论",
        ]
    )

    await build_agent_graph(llm=llm, session_factory=tool_db).ainvoke(new_agent_state("看看"))

    second_round_messages = llm.requests[2]["messages"]
    assistants = [m for m in second_round_messages if m["role"] == "assistant"]
    assert len(assistants) == 1, "同一轮的两个调用必须合成一条 assistant 消息"
    assert len(assistants[0]["tool_calls"]) == 2
    tools = [m for m in second_round_messages if m["role"] == "tool"]
    assert len(tools) == 2
    assert {m["tool_call_id"] for m in tools} == {
        call["id"] for call in assistants[0]["tool_calls"]
    }, "每个 tool 结果的 tool_call_id 必须能在上一条 assistant 消息里找到对应调用"


async def test_tools_still_call_service_directly(tool_db):
    """顺带确认这两个 Tool 本身没被牵连：仍然只调 Service、返回 dict。"""
    device_id = await _seeded_device(tool_db)

    health = await get_device_health_summary_tool(device_id, session_factory=tool_db)
    located = await get_device_by_code_tool("RECON-T-007", session_factory=tool_db)

    assert type(health) is dict and type(located) is dict
    assert located["id"] == device_id
    assert health["device_id"] == device_id


# --- 一、协议形状的逐项锁定 -------------------------------------------------


def _raw(round_no: int, call_id: str, name: str = "t", args: str = "{}", result: str = "r") -> ToolTurn:
    return ToolTurn(round_no=round_no, call_id=call_id, name=name, arguments=args, result=result)


def _roles(messages: list[dict]) -> list[str]:
    return [message["role"] for message in messages]


async def test_item1_single_call_single_round_shape():
    llm = StubLLM([""])
    await chat_with_tools(
        llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "A")]
    )
    messages = llm.requests[0]["messages"]
    assert _roles(messages) == ["system", "user", "assistant", "tool"]
    assert [c["id"] for c in messages[2]["tool_calls"]] == ["A"]
    assert messages[3]["tool_call_id"] == "A"


async def test_item2_two_calls_one_round_emit_exactly_one_assistant():
    llm = StubLLM([""])
    await chat_with_tools(
        llm,
        system="s",
        user="u",
        tools=TOOL_SCHEMAS,
        model="m",
        turns=[_raw(1, "A"), _raw(1, "B")],
    )
    messages = llm.requests[0]["messages"]
    assert _roles(messages) == ["system", "user", "assistant", "tool", "tool"]
    assert [c["id"] for c in messages[2]["tool_calls"]] == ["A", "B"]
    assert [m["tool_call_id"] for m in messages[3:]] == ["A", "B"]


async def test_item3_two_rounds_keep_the_interleaved_order():
    """顺序必须是 assistant(A) tool(A) assistant(B) tool(B)。

    明令禁止的两种"看着也能用"的错法：把 A、B 合并进一条 assistant，
    或者把两条 tool 消息堆到两条 assistant 之后（那样第二条 tool 就找不到自己的配对了）。
    """
    llm = StubLLM([""])
    await chat_with_tools(
        llm,
        system="s",
        user="u",
        tools=TOOL_SCHEMAS,
        model="m",
        turns=[_raw(1, "A"), _raw(2, "B")],
    )
    messages = llm.requests[0]["messages"]
    assert _roles(messages) == ["system", "user", "assistant", "tool", "assistant", "tool"]
    assert [len(m["tool_calls"]) for m in messages if m["role"] == "assistant"] == [1, 1]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["A", "B"]


async def test_item4_assistant_content_is_none_and_tool_calls_survive():
    """协议要求带 tool_calls 的 assistant 消息 content 为 None。

    这里把它钉死：将来若 SDK 序列化改成 ""（空字符串）或漏掉 content 键，
    这条会红——那正是端点侧最容易翻脸的地方。
    """
    llm = StubLLM([""])
    await chat_with_tools(
        llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "A"), _raw(1, "B")]
    )
    assistant = [m for m in llm.requests[0]["messages"] if m["role"] == "assistant"][0]
    assert assistant["content"] is None
    assert "content" in assistant
    assert len(assistant["tool_calls"]) == 2
    assert all(call["type"] == "function" for call in assistant["tool_calls"])
    assert all("function" in call and "arguments" in call["function"] for call in assistant["tool_calls"])


async def test_item5_reconstruction_currently_does_not_validate_tool_call_id():
    """记录现状，不是安全保证。

    想构造"assistant 里 id=A、tool 消息里 id=B"的错配，从公开入口是**做不到**的：
    两边的 id 都取自同一个 ToolTurn.call_id。所以真正能漏的是"上游根本没给 call_id"——
    _turns_from_state 用 str(entry.get("call_id", "")) 兜成空串，重建就照原样发出去。
    这条用例锁的是"当前没有任何校验"这个事实，为后续是否加校验留一个对照点。
    """
    llm = StubLLM([""])
    await chat_with_tools(
        llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "")]
    )
    messages = llm.requests[0]["messages"]
    assert messages[2]["tool_calls"][0]["id"] == ""
    assert messages[3]["tool_call_id"] == ""


async def test_item7_duplicate_call_id_is_passed_through_unchanged():
    """记录现状：同一轮两个调用用了相同 id，重建不报错、不去重。

    两个 tool 消息会带同一个 tool_call_id，端点很可能 400 或把结果配给错的调用。
    本条只固定"当前行为"，不代表这个行为是对的。
    """
    llm = StubLLM([""])
    await chat_with_tools(
        llm,
        system="s",
        user="u",
        tools=TOOL_SCHEMAS,
        model="m",
        turns=[_raw(1, "same"), _raw(1, "same")],
    )
    messages = llm.requests[0]["messages"]
    assistants = [m for m in messages if m["role"] == "assistant"]
    tools = [m for m in messages if m["role"] == "tool"]
    assert len(assistants) == 1
    assert [c["id"] for c in assistants[0]["tool_calls"]] == ["same", "same"]
    assert [t["tool_call_id"] for t in tools] == ["same", "same"]


async def test_item8_non_monotonic_round_order_currently_splits_groups():
    """记录现状：round 序列 [1,2,1] 会被拆成 3 组，而不是把两个 round=1 合并。

    当前生产路径不可能产生这种输入（round_no 由 executor 单点递增、按轮整批追加），
    所以这是"未来改动才会踩"的隐式前提，不是现在的 bug。
    每组内部配对依然合法，因此协议上仍然可发送——只是历史被拆细了。
    """
    llm = StubLLM([""])
    await chat_with_tools(
        llm,
        system="s",
        user="u",
        tools=TOOL_SCHEMAS,
        model="m",
        turns=[_raw(1, "A"), _raw(2, "B"), _raw(1, "C")],
    )
    messages = llm.requests[0]["messages"]
    assistants = [m for m in messages if m["role"] == "assistant"]
    assert [len(a["tool_calls"]) for a in assistants] == [1, 1, 1]
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == ["A", "B", "C"]


async def test_every_tool_message_follows_its_own_assistant_message():
    """跨所有形状都成立的不变式：tool 消息必须紧跟在含该 id 的 assistant 消息之后。

    这条不是"当前行为记录"，而是重建算法真正的正确性条件——上面那些
    单轮/多轮/多调用的用例都是它的具体切面。
    """
    llm = StubLLM([""])
    turns = [_raw(1, "A"), _raw(1, "B"), _raw(2, "C"), _raw(3, "D"), _raw(3, "E")]
    await chat_with_tools(llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=turns)

    messages = llm.requests[0]["messages"]
    open_ids: set[str] = set()
    for message in messages:
        if message["role"] == "assistant":
            assert not open_ids, "上一批 tool 结果还没配完，就发出了新的 assistant 消息"
            open_ids = {call["id"] for call in message["tool_calls"]}
            assert len(message["tool_calls"]) == len(open_ids), "同一轮内出现重复 tool_call_id"
        elif message["role"] == "tool":
            assert message["tool_call_id"] in open_ids
            open_ids.discard(message["tool_call_id"])
    assert not open_ids, "有调用没有收到对应的 tool 结果"
    assert _roles(messages) == [
        "system",
        "user",
        "assistant",
        "tool",
        "tool",
        "assistant",
        "tool",
        "assistant",
        "tool",
        "tool",
    ]


# --- Day 20 R1：回喂压缩（方案 C+A，N=2000 字符） ----------------------------
#
# 只压 `_to_tool_messages` 这一个回放出口：State 里的 tool_inputs.result、
# observations、result_bytes 可观测性全都不动，analysis 仍读全量。


def _tool_messages(messages: list[dict]) -> list[dict]:
    return [m for m in messages if m["role"] == "tool"]


async def test_r1_over_limit_result_truncated_to_2000_chars_with_suffix():
    """超过 2000 字符：截到 2000 字符 + 固定尾缀，尾缀带原始长度。"""
    original = "x" * 5000
    llm = StubLLM([""])
    await chat_with_tools(
        llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "A", result=original)]
    )

    content = _tool_messages(llm.requests[0]["messages"])[0]["content"]
    suffix = "\n...[结果被截断，原长度 5000 字符]"
    assert content == "x" * 2000 + suffix
    assert len(content) <= 2000 + len(suffix), "正文部分不得超出 2000 字符"


async def test_r1_at_limit_and_under_limit_verbatim():
    """恰好 2000 字符原样；不足 2000 原样；都不带尾缀。"""
    for size in (2000, 1999):
        original = "y" * size
        llm = StubLLM([""])
        await chat_with_tools(
            llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "A", result=original)]
        )
        content = _tool_messages(llm.requests[0]["messages"])[0]["content"]
        assert content == original
        assert "被截断" not in content


async def test_r1_suffix_reports_true_original_length():
    """原始长度按**字符数**计（不是字节），且截断保留的是前 2000 个字符。"""
    original = "甲" * 1500 + "乙" * 501  # 2001 个字符；按字节会是 6003
    llm = StubLLM([""])
    await chat_with_tools(
        llm, system="s", user="u", tools=TOOL_SCHEMAS, model="m", turns=[_raw(1, "A", result=original)]
    )

    content = _tool_messages(llm.requests[0]["messages"])[0]["content"]
    suffix = "\n...[结果被截断，原长度 2001 字符]"
    assert content == "甲" * 1500 + "乙" * 500 + suffix
    assert content.endswith(suffix)


async def test_r1_truncation_keeps_pairing_roles_and_ids():
    """同轮两个调用，一个超限一个不超：只有超限那条 content 变，配对/ID/角色不动。"""
    long_result = "z" * 3000
    llm = StubLLM([""])
    await chat_with_tools(
        llm,
        system="s",
        user="u",
        tools=TOOL_SCHEMAS,
        model="m",
        turns=[_raw(1, "A", result=long_result), _raw(1, "B", result="短结果")],
    )

    messages = llm.requests[0]["messages"]
    assert _roles(messages) == ["system", "user", "assistant", "tool", "tool"]
    tools = _tool_messages(messages)
    assert [t["tool_call_id"] for t in tools] == ["A", "B"]
    assert tools[0]["content"].startswith("z" * 2000)
    assert tools[0]["content"].endswith("...[结果被截断，原长度 3000 字符]")
    assert tools[1]["content"] == "短结果"
