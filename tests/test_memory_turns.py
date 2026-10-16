"""Day 9 Step 4：跨轮记忆的行为测试（history / turn_boundaries / turn_end）。

桩 LLM + MemorySaver，验证的**不是模型理解**，而是"记忆真的被送到提示词里了"：
第二轮 intent 的请求里必须出现第一轮的问答——这是 Day 9"证明它记得上一轮"的实现。

缺口纪律（docs/memory-design.md §4）：喂给模型的每一条跨轮内容都来自本回合切片或
history。所以这里有四组对照——两条"看得见"（拿到历史问答、本回合自己的工具重放仍完好）
和两条"不看见"（旧工具记录不进 executor、不空转）。
"""

import json

import pytest
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state
from app.core.enums import DeviceStatus
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate


def intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _thread(tid: str) -> dict:
    return {"configurable": {"thread_id": tid}}


def _happy_turn(device_id: int, reply: str) -> list:
    """一问一答的完整回合脚本：意图 → 调工具 → 不再要工具 → 结论。"""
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
        d3 = await _seed.add_device(session, "MEM-T-003", DeviceStatus.normal)
        d5 = await _seed.add_device(session, "MEM-T-005", DeviceStatus.normal)
        return d3.id, d5.id


# --- 入册：写入方与条目契约 -------------------------------------------------


async def test_single_turn_records_exactly_one_history_entry(memory_db):
    from app.agent.state import HISTORY_ENTRY_KEYS

    d3, _ = await _seed_two_devices(memory_db)
    llm = StubLLM(_happy_turn(d3, "结论：正常。"))

    out = await build_agent_graph(llm=llm, session_factory=memory_db).ainvoke(
        new_agent_state("3 号机怎么样")
    )

    assert len(out["history"]) == 1
    entry = out["history"][0]
    assert set(entry) == set(HISTORY_ENTRY_KEYS)
    assert entry == {
        "user_input": "3 号机怎么样",
        "final_answer": "结论：正常。",
        "history_status": "ok",
    }


async def test_analysis_failure_is_still_recorded_with_failed_status(memory_db):
    """analysis 失败也进历史（"零 app 改动"的验证）。

    脚本只给 2 条：第 3 次调用（analysis）时桩耗尽抛 IndexError，被 analysis 自己的
    except 接住——这就是"模型侧故障"的复现。条目必须仍入册且 history_status=failed——
    否则纠正闭环在模型故障这类失败上是断的（Day 7 D-1 同一思路）。
    """
    llm = StubLLM([intent_json("device_health_summary", None), text("")])

    out = await build_agent_graph(llm=llm, session_factory=memory_db).ainvoke(
        new_agent_state("随便看看")
    )

    assert len(out["history"]) == 1
    assert out["history"][0]["history_status"] == "failed"
    assert out["history"][0]["final_answer"] == "无法生成分析结果：模型调用失败。"


async def test_failed_status_reads_only_the_current_turn_slice(memory_db):
    """history_status 判定读切片（memory-design.md §2.1 的单列纪律）。

    轮 1：工具参数不合法被拒（errors 非空，但最终回答正常）；轮 2：干干净净。
    全量 errors 必须仍留着轮 1 的记录（审计），但轮 2 的 history_status 不能被它带成 failed。
    """
    d3, _ = await _seed_two_devices(memory_db)
    llm = StubLLM(
        [
            intent_json("device_health_summary", d3),
            tool_calls(("get_device_health_summary", {"device_id": "abc"})),
            text(""),
            "结论一",
            intent_json("device_health_summary", d3),
            text(""),
            "结论二",
        ]
    )
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-status-slice")

    await graph.ainvoke(new_agent_state("3 号机"), cfg)
    out = await graph.ainvoke({"user_input": "再看看"}, cfg)

    assert any("参数不合法" in error for error in out["errors"]), "全量 errors 是审计，必须保留"
    assert out["history"][0]["history_status"] == "failed"
    assert out["history"][1]["history_status"] == "ok"


# --- 消费：记忆被送到提示词 -------------------------------------------------


async def test_second_turn_intent_prompt_receives_first_turn_qa(memory_db):
    """Day 9 的目标测试：记忆真的被送到提示词里了。

    第一轮问"3 号机怎么样"，第二轮问"5 号机呢"。第二轮 intent 的请求（第 5 次调用，
    索引 4）里必须同时出现第一轮的问题与回答——只验证"送进去了"，不验证模型理解。
    """
    d3, d5 = await _seed_two_devices(memory_db)
    llm = StubLLM(_happy_turn(d3, "一号结论：3 号机正常。") + _happy_turn(d5, "二号结论。"))
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-prompt")

    await graph.ainvoke(new_agent_state("3 号机怎么样"), cfg)
    out = await graph.ainvoke({"user_input": "5 号机呢"}, cfg)

    # 先认门牌再查内容：索引 4 必须是第二轮的 intent（防索引假设随测试漂移）
    assert "意图识别器" in llm.system_prompt(4)
    # 单轮保真：没有历史时提示词形态与记忆之前完全一致（原样问题，不包 JSON）
    assert llm.requests[0]["messages"][1]["content"] == "3 号机怎么样"
    second_user = llm.requests[4]["messages"][1]["content"]
    assert "3 号机怎么样" in second_user
    assert "一号结论：3 号机正常。" in second_user
    assert len(out["history"]) == 2


async def test_two_turns_append_exactly_two_entries(memory_db):
    """咬 M-4 的双份风险：reducer + "读旧值返回全量"会让两轮变成 3-4 条。

    turn_end 只返回增量 [entry]。这里把"恰好 2 条"钉住，第二轮只传 user_input 一个键。
    """
    d3, d5 = await _seed_two_devices(memory_db)
    llm = StubLLM(_happy_turn(d3, "一号结论。") + _happy_turn(d5, "二号结论。"))
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-two-turns")

    await graph.ainvoke(new_agent_state("3 号机怎么样"), cfg)
    out = await graph.ainvoke({"user_input": "5 号机呢"}, cfg)

    assert [e["user_input"] for e in out["history"]] == ["3 号机怎么样", "5 号机呢"]
    assert [e["final_answer"] for e in out["history"]] == ["一号结论。", "二号结论。"]


async def test_history_window_keeps_only_the_most_recent_turns(memory_db):
    """窗口裁剪：MEMORY_WINDOW=5 之外的最旧轮不再进提示词。

    跑 7 轮（每轮 3 次调用：意图 + executor 无工具 + 分析）。第 7 轮的 intent 只能
    看见第 2–6 轮（最近 5 条），第 1 轮必须已被裁掉。
    """
    d3, _ = await _seed_two_devices(memory_db)
    script: list = []
    for i in range(7):
        script += [intent_json("device_health_summary", d3), text(""), f"结论{i}"]
    llm = StubLLM(script)
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-window")

    await graph.ainvoke(new_agent_state("问题0"), cfg)
    for i in range(1, 7):
        await graph.ainvoke({"user_input": f"问题{i}"}, cfg)

    assert "意图识别器" in llm.system_prompt(18)  # 第 7 轮的 intent（6 轮 × 3 次 = 索引 18）
    window = llm.requests[18]["messages"][1]["content"]
    assert "问题5" in window and "结论5" in window
    assert "问题0" not in window and "结论0" not in window


# --- 缺口回归：切片之外的东西一律不可见 -------------------------------------


async def test_second_turn_does_not_spin_when_model_requests_no_tools(memory_db):
    """缺口 1（轮号撞车）的跨轮回归：旧记录不能被认领成"本轮动过工具"。

    轮 1 调过工具（tool_inputs 有记录）；轮 2 模型一个工具都不要。修前（round 号相等
    判据）旧记录会让路由误判，executor 最多空转 4 次——脚本垫了冗余条目，让空转以
    断言失败（而不是 IndexError）暴露。
    """
    d3, _ = await _seed_two_devices(memory_db)
    llm = StubLLM(
        _happy_turn(d3, "结论一")
        + [
            intent_json("device_health_summary", d3),
            text(""),
            "结论二",
            "（只有修前的空转才会读到这条）",
        ]
    )
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-spin")

    await graph.ainvoke(new_agent_state("3 号机"), cfg)
    out = await graph.ainvoke({"user_input": "再看看"}, cfg)

    assert len(llm.requests) == 7, (
        f"轮 2 应恰好 3 次调用（意图+executor+分析），全程 7 次；实际 {len(llm.requests)}"
        "——多于 7 即旧 tool_inputs 被认领成了本轮动作"
    )
    assert out["tool_round"] == 1
    assert out["history"][1]["history_status"] == "ok"


async def test_second_turn_executor_sees_only_this_turns_tool_records(memory_db):
    """缺口 2（意外喂历史）的跨轮回归：回喂只含本回合切片。

    - 轮 2 的第一次 executor 请求必须是"system+user"两条——不能带上轮 1 的工具往返；
    - 轮 2 内部的重放仍然完好：第二次 executor 请求必须带上轮 2 自己的 call。
    """
    d3, d5 = await _seed_two_devices(memory_db)
    llm = StubLLM(_happy_turn(d3, "结论一") + _happy_turn(d5, "结论二"))
    graph = build_agent_graph(llm=llm, session_factory=memory_db, checkpointer=MemorySaver())
    cfg = _thread("mem-replay")

    await graph.ainvoke(new_agent_state("3 号机"), cfg)
    await graph.ainvoke({"user_input": "5 号机呢"}, cfg)

    assert "可以调用随本消息一起给出的工具" in llm.system_prompt(5)
    # 轮 2 第一次 executor（索引 5）：只有 system + user，没有上轮重放
    assert [m["role"] for m in llm.requests[5]["messages"]] == ["system", "user"]
    # 轮 2 第二次 executor（索引 6）：本回合自己的 tool 记录在场，"call_2_0"（轮 1 的）不在
    second_turn_ids = [
        m.get("tool_call_id") for m in llm.requests[6]["messages"] if m["role"] == "tool"
    ]
    assert second_turn_ids == ["call_6_0"]
