"""LangGraph 图装配：节点逻辑在 `app/agent/nodes.py`，这里只连线。

    START → intent → (planner | analysis)
    planner → (risk_check | analysis)
    risk_check → (executor | confirm_gate)
    executor → analysis → END
    confirm_gate → analysis

Risk Check 刻意放在 executor **之前**。AGENTS.md §5 的示意图把它画在结果分析之后，
但同文件 §7 要求高风险走 `Risk Check → Human Confirmation → Tool`。只有放在执行前
才可能拦得住，因此按 §7 取安全侧解释。

本模块不 import `app.core.database`：会话工厂由调用方注入，图自己绑不上任何具体库。
"""

from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.nodes import (
    make_analysis_node,
    make_confirm_gate_node,
    make_executor_node,
    make_intent_node,
    make_planner_node,
    make_risk_check_node,
    route_after_intent,
    route_after_planner,
    route_after_risk_check,
)
from app.agent.state import AgentState
from app.core.config import get_settings


def build_agent_graph(
    *,
    llm: Any,
    session_factory: async_sessionmaker[AsyncSession],
    model: str | None = None,
) -> CompiledStateGraph:
    """装配并编译 Agent 图。

    `llm` 与 `session_factory` 都必填：前者决定模型调用打到哪儿（测试注入桩客户端，
    永不出网），后者决定 Tool 连哪个库（测试注入测试库工厂）。默认值会让"忘记注入"
    变成静默读写开发库，和 Day 4 Tool 层同一条理由。

    `model` 不传时取 `settings.llm_model`，这是 `LLM_MODEL` 配置项的第一个消费方。
    """
    resolved_model = model or get_settings().llm_model

    graph: StateGraph[AgentState, Any, Any, AgentState] = StateGraph(AgentState)
    graph.add_node("intent", make_intent_node(llm, resolved_model))
    graph.add_node("planner", make_planner_node())
    graph.add_node("risk_check", make_risk_check_node())
    graph.add_node("confirm_gate", make_confirm_gate_node())
    graph.add_node("executor", make_executor_node(session_factory))
    graph.add_node("analysis", make_analysis_node(llm, resolved_model))

    graph.add_edge(START, "intent")
    graph.add_conditional_edges(
        "intent",
        route_after_intent,
        {"planner": "planner", "analysis": "analysis"},
    )
    graph.add_conditional_edges(
        "planner",
        route_after_planner,
        {"risk_check": "risk_check", "analysis": "analysis"},
    )
    graph.add_conditional_edges(
        "risk_check",
        route_after_risk_check,
        {"executor": "executor", "confirm_gate": "confirm_gate"},
    )
    graph.add_edge("executor", "analysis")
    graph.add_edge("confirm_gate", "analysis")
    graph.add_edge("analysis", END)

    return graph.compile()
