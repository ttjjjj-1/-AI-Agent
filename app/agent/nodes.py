"""Agent 节点：读 state → 决定做什么 → 调 Tool/LLM → 写回 state。

本模块**不写业务规则**（统计口径、窗口、状态语义全在 Service），也**不 import
app.core.database / openai**：LLM 客户端、会话工厂、模型名一律由 build_agent_graph
注入。所有依赖都从参数来，节点才是可单测的纯异步函数。
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from app.agent.prompts import ANALYSIS_SYSTEM_PROMPT, INTENT_SYSTEM_PROMPT
from app.agent.state import AgentState
from app.core.llm import chat
from app.tools.device_tools import get_device_health_summary_tool

# Day 5 只有一个只读 Tool 能真执行。
READ_ONLY_INTENTS = frozenset({"device_health_summary"})
HIGH_RISK_INTENTS = frozenset({"device_control", "threshold_change"})
KNOWN_INTENTS = READ_ONLY_INTENTS | HIGH_RISK_INTENTS | {"unknown"}

# 步骤名 → 工具。**这张表就是授权边界**：不在表里的步骤，即使路由出错也执行不了，
# executor 只会记一条 error。风险拦截靠路由，"能执行什么"靠这张表，两道都必须在。
TOOL_BY_STEP: dict[str, Callable[..., Awaitable[dict[str, Any]]]] = {
    "get_device_health_summary": get_device_health_summary_tool,
}

NodeFn = Callable[[AgentState], Awaitable[dict[str, Any]]]


def _restated(state: AgentState, key: str) -> list[Any]:
    """LangGraph 对无 reducer 的字段是"最后写入者胜"，追加前必须把旧值取全。"""
    return list(state.get(key, []))  # type: ignore[arg-type]


def _parse_json_object(text: str) -> dict[str, Any]:
    """从模型输出里取出一个 JSON 对象。

    容忍 ```json 围栏（模型很爱加），但不容忍解析失败——解析不了就抛，
    由调用节点记进 errors，绝不猜意图继续往下走。
    """
    body = text.strip()
    if body.startswith("```"):
        body = body.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("模型输出不是 JSON 对象")
    return data


def _parse_device_id(value: Any) -> int | None:
    """把模型给的 device_id 清洗成 int 或 None，不做任何业务判断。"""
    if isinstance(value, bool):
        # bool 是 int 的子类：true 绝不能被当成设备 1
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def make_intent_node(llm: Any, model: str) -> NodeFn:
    async def intent_node(state: AgentState) -> dict[str, Any]:
        try:
            raw = await chat(
                llm, system=INTENT_SYSTEM_PROMPT, user=state["user_input"], model=model
            )
            parsed = _parse_json_object(raw)
        except Exception as exc:
            # 模型不可用或输出不是 JSON：不崩、不猜，写进 errors 让路由改道。
            # 只记异常类型名：SDK 的异常文本可能带请求 URL 等信息，不进 state。
            return {"intent": None, "errors": _restated(state, "errors") + [f"意图识别失败：{type(exc).__name__}"]}
        name = parsed.get("intent")
        if name not in KNOWN_INTENTS:
            return {"intent": None, "errors": _restated(state, "errors") + [f"未授权的意图：{name}"]}
        return {"intent": name, "device_id": _parse_device_id(parsed.get("device_id"))}

    return intent_node


def make_planner_node() -> NodeFn:
    """规则映射（Day 5 刻意不用 LLM 做 planning）。"""

    async def planner_node(state: AgentState) -> dict[str, Any]:
        intent = state.get("intent")
        errors = _restated(state, "errors")
        if intent in READ_ONLY_INTENTS:
            if state.get("device_id") is None:
                return {
                    "plan": [],
                    "errors": errors + [f"意图 {intent} 需要数字 device_id，但未从输入中解析到"],
                }
            return {"plan": ["get_device_health_summary"], "errors": errors}
        if intent in HIGH_RISK_INTENTS:
            # 步骤名沿用 intent 名：它不在 TOOL_BY_STEP 里，Risk Check 也应在前面拦住。
            return {"plan": [intent], "errors": errors}
        return {"plan": [], "errors": errors + ["没有可执行的意图"]}

    return planner_node


def make_risk_check_node() -> NodeFn:
    """按意图判定风险等级。判定依据是分类结果，不是"当前恰好没有写工具"。"""

    async def risk_check_node(state: AgentState) -> dict[str, Any]:
        risk = "high" if state.get("intent") in HIGH_RISK_INTENTS else "low"
        return {"risk_level": risk}

    return risk_check_node


def make_confirm_gate_node() -> NodeFn:
    """高风险闸门：不调用任何 Tool、不写任何数据，只留一条拦停说明。

    Phase 8 会把这个节点换成 LangGraph interrupt() + checkpointer，实现"暂停等人确认
    后继续"。现在它只能拦停并说明，不能恢复执行——这两件事不要混为一谈。
    """

    async def confirm_gate_node(state: AgentState) -> dict[str, Any]:
        steps = state.get("plan") or [state.get("intent")]
        blocked = ", ".join(str(step) for step in steps)
        note = (
            f"高风险操作（{blocked}）已被风险检查拦下：需要人工确认后才能执行，"
            "本轮未调用任何工具。"
        )
        return {"observations": _restated(state, "observations") + [note]}

    return confirm_gate_node


def make_executor_node(
    session_factory: Callable[[], Any],
) -> NodeFn:
    async def executor_node(state: AgentState) -> dict[str, Any]:
        observations = _restated(state, "observations")
        tool_calls = _restated(state, "tool_calls")
        errors = _restated(state, "errors")
        for step in state.get("plan", []):
            tool = TOOL_BY_STEP.get(step)
            if tool is None:
                errors = errors + [f"步骤 {step} 没有已授权的工具，跳过"]
                continue
            tool_calls = tool_calls + [step]  # 调用发生过就要留痕，失败也一样
            try:
                result = await tool(
                    state.get("device_id"), session_factory=session_factory
                )
            except Exception as exc:
                observations = observations + [f"{step} 执行失败"]
                errors = errors + [f"{step} 失败：{type(exc).__name__}"]
                continue
            observations = observations + [f"{step} 结果：{json.dumps(result, ensure_ascii=False)}"]
        return {"observations": observations, "tool_calls": tool_calls, "errors": errors}

    return executor_node


def make_analysis_node(llm: Any, model: str) -> NodeFn:
    async def analysis_node(state: AgentState) -> dict[str, Any]:
        facts = {
            "user_input": state["user_input"],
            "intent": state.get("intent"),
            "risk_level": state.get("risk_level"),
            "observations": state.get("observations", []),
            "errors": state.get("errors", []),
        }
        try:
            answer = await chat(
                llm,
                system=ANALYSIS_SYSTEM_PROMPT,
                user=json.dumps(facts, ensure_ascii=False),
                model=model,
            )
        except Exception as exc:
            return {
                "final_answer": "无法生成分析结果：模型调用失败。",
                "errors": _restated(state, "errors") + [f"结果分析失败：{type(exc).__name__}"],
            }
        if not answer.strip():
            return {
                "final_answer": "模型未返回内容，未能给出结论。",
                "errors": _restated(state, "errors") + ["结果分析：模型返回空内容"],
            }
        return {"final_answer": answer}

    return analysis_node


def route_after_intent(state: AgentState) -> str:
    return "planner" if state.get("intent") else "analysis"


def route_after_planner(state: AgentState) -> str:
    return "risk_check" if state.get("plan") else "analysis"


def route_after_risk_check(state: AgentState) -> str:
    return "confirm_gate" if state.get("risk_level") == "high" else "executor"
