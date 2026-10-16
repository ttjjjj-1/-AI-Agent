"""Day 10 Step 2：跨轮评测的 case 间隔离反例（E-2 裁定 B 的落点 (b)）。

E-2 裁定：隔离由**构造**保证——runner 每条 case 新建 graph + MemorySaver，
不靠"记得传新 thread"。这里钉住那个构造的行为（设计文档 §5 的要求：
反例验证的是"隔离生效"，不是"隔离存在"）：

1. 正面：两个 invoker（各自新建）各跑一段两轮对话，case 2 的 history 与
   出站提示词里不含 case 1 的问答文本；
2. 反面（能失败证明）：同一 saver + 同一 thread 续跑第二段对话时，history 的
   add reducer 会让上一段的问答漏进下一段——证明正面断言不是恒真。
"""

import json

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.core.enums import DeviceStatus
from evals.runner import make_cross_turn_invoker
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate


def intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _happy_turn(device_id: int, reply: str) -> list:
    """一问一答的完整回合脚本：意图 → 调工具 → 不再要工具 → 结论（4 次调用）。"""
    return [
        intent_json("device_health_summary", device_id),
        tool_calls(("get_device_health_summary", {"device_id": device_id})),
        text(""),
        reply,
    ]


@pytest.fixture
async def memory_db(test_schema, test_sessionmaker):
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _seed_two_devices(factory) -> tuple[int, int]:
    async with factory() as session:
        d3 = await _seed.add_device(session, "XT-003", DeviceStatus.normal)
        d5 = await _seed.add_device(session, "XT-005", DeviceStatus.normal)
        return d3.id, d5.id


async def test_two_cases_do_not_contaminate_each_other(memory_db):
    """E-2 的正面反例：case 2 的第二轮 history 里没有 case 1 的问答文本。

    两个 invoker 各自新建 graph + MemorySaver（harness 的实际构造）。如果谁把
    make_cross_turn_invoker 改成"模块级共享 saver + 固定 thread"，这条会立刻红。
    """
    d3, d5 = await _seed_two_devices(memory_db)
    llm = StubLLM(
        _happy_turn(d3, "甲组结论一")
        + _happy_turn(d3, "甲组结论二")
        + _happy_turn(d5, "乙组结论一")
        + _happy_turn(d5, "乙组结论二")
    )

    invoke_a = make_cross_turn_invoker(llm, memory_db, "case-a")
    invoke_b = make_cross_turn_invoker(llm, memory_db, "case-b")
    await invoke_a(0, "甲组问题一")
    state_a = await invoke_a(1, "甲组问题二")
    await invoke_b(0, "乙组问题一")
    state_b = await invoke_b(1, "乙组问题二")

    # case 1 自身两轮完整
    assert [e["user_input"] for e in state_a["history"]] == ["甲组问题一", "甲组问题二"]
    # case 2 的 history 只有自己的两轮——没有 case 1 的任何文本
    assert [e["user_input"] for e in state_b["history"]] == ["乙组问题一", "乙组问题二"]
    # case 2 第一轮（第 9 次调用 = 索引 8）是"新开头"：无历史 → 原样问题（单轮形态）
    assert llm.requests[8]["messages"][1]["content"] == "乙组问题一"
    # case 2 第二轮（索引 12）收到了自己的第一轮问答，但不含 case 1 的内容
    assert "意图识别器" in llm.system_prompt(12)
    second_turn_prompt = llm.requests[12]["messages"][1]["content"]
    assert "乙组问题一" in second_turn_prompt and "乙组结论一" in second_turn_prompt
    assert "甲组" not in second_turn_prompt


async def test_shared_saver_and_thread_would_contaminate(memory_db):
    """能失败证明：把构造打破（同一 saver + 同一 thread 续跑第二段对话），
    case 1 的问答会出现在 case 2 第一轮的提示词里——history 是 add reducer 字段，
    输入里给的新 state 不会覆盖旧条目（new_agent_state 的 history=[] 也是加法）。

    这条锁的是"失败长什么样"：上面那条正面反例的断言之所以有意义，
    就因为有这个失败模式真实存在。
    """
    d3, d5 = await _seed_two_devices(memory_db)
    llm = StubLLM(
        _happy_turn(d3, "甲组结论一")
        + _happy_turn(d3, "甲组结论二")
        + _happy_turn(d5, "乙组结论一")
    )
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = {"configurable": {"thread_id": "shared-thread"}}

    await graph.ainvoke(new_agent_state("甲组问题一"), cfg)
    await graph.ainvoke({"user_input": "甲组问题二"}, cfg)
    out = await graph.ainvoke(new_agent_state("乙组问题一"), cfg)

    # 乙组第一轮的 intent 请求（第 9 次调用，索引 8）里带着甲组的问答——污染发生
    contaminated = llm.requests[8]["messages"][1]["content"]
    assert "甲组问题一" in contaminated and "甲组结论一" in contaminated
    # history 也没被"新 state"清掉：甲的 2 条 + 乙的 1 条
    assert len(out["history"]) == 3
