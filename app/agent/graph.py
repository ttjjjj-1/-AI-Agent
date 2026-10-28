"""LangGraph 图装配：节点逻辑在 `app/agent/nodes.py`，这里只连线。

    START → turn_start → intent → (planner | analysis)
    planner → (risk_check | analysis)
    risk_check → (executor | confirm_gate)             # 非 HITL
    risk_check → (executor | propose_control | confirm_gate)  # HITL：device_control 先提案
    propose_control → confirm_gate                    # HITL 提案，不执行
    executor → (executor | confirm_gate | analysis)     # Day 6 的回环，受 MAX_TOOL_ROUNDS 约束
    confirm_gate → analysis                            # 无 checkpointer / 非 HITL
    confirm_gate → (analysis | execute_approved)       # 有 checkpointer（HITL）
    execute_approved → analysis                        # 只执行被批准的那一条
    analysis → turn_end → END

turn_start / turn_end 是每轮一头一尾：前者归零单轮字段并重算回合边界，后者把
本轮问答入册 history（跨轮记忆的写入方）。节点内部规则见 nodes.py。

Risk Check 刻意放在 executor **之前**。AGENTS.md §5 的示意图把它画在结果分析之后，
但同文件 §7 要求高风险走 `Risk Check → Human Confirmation → Tool`。只有放在执行前
才可能拦得住，因此按 §7 取安全侧解释。

本模块不 import `app.core.database`：会话工厂由调用方注入，图自己绑不上任何具体库。
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.nodes import (
    make_analysis_node,
    make_confirm_gate_node,
    make_execute_approved_node,
    make_executor_node,
    make_hitl_confirm_gate_node,
    make_intent_node,
    make_planner_node,
    make_propose_control_node,
    make_risk_check_node,
    make_turn_end_node,
    make_turn_start_node,
    route_after_confirm_gate,
    route_after_executor,
    route_after_intent,
    route_after_planner,
    route_after_risk_check,
    route_after_risk_check_hitl,
)
from app.agent.state import MAX_TOOL_ROUNDS, AgentState
from app.core.config import get_settings
from app.observability.trace_store import TraceStore
from app.services import memory_service
from app.tools.memory_tools import memory_payload

# recursion_limit 只是最后保险：LangGraph 1.2.15 的默认值是 10007，等于不设防。
# 真正的上限是 MAX_TOOL_ROUNDS（在 route_after_executor 里判）。这里按"每轮 executor
# 约 2 个 superstep + 首尾节点（turn_start 与 turn_end）+ 余量"折算，越界时能早一步
# 报错而不是烧上万次调用。
RECURSION_LIMIT = 2 * MAX_TOOL_ROUNDS + 10


def build_agent_graph(
    *,
    llm: Any,
    session_factory: async_sessionmaker[AsyncSession],
    model: str | None = None,
    checkpointer: Any | None = None,
    retriever_provider: Callable[[], Awaitable[Any]] | None = None,
    rewriter: Any | None = None,
    hitl: bool | None = None,
    trace: TraceStore | None = None,
    observability_factory: async_sessionmaker[AsyncSession] | None = None,
) -> CompiledStateGraph:
    """装配并编译 Agent 图。

    `llm` 与 `session_factory` 都必填：前者决定模型调用打到哪儿（测试注入桩客户端，
    永不出网），后者决定 Tool 连哪个库（测试注入测试库工厂）。默认值会让"忘记注入"
    变成静默读写开发库，和 Day 4 Tool 层同一条理由。

    `checkpointer` 刻意**无默认值**：编译时挂了 checkpointer 而不带 thread_id 调用会
    直接报错，给默认值等于静默改变既有调用点的语义。脚本级多轮由调用方显式传入
    MemorySaver 并自持 thread_id（docs/memory-design.md §5）。

    `retriever_provider` 与上面两个相反，**有默认值 `None`**，理由不是省事而是数量级：
    `build_agent_graph` 的 48 个调用点里 46 个在 tests/，必填要把它们全改一遍。漏传的
    风险没有消失，它换了个地方——由一条 AST 守卫（扫 `app/` 下所有调用点）与一条
    FAILED 测试兜住，见 docs/rag-design.md §14.8 R3。

    `hitl` 默认 `None` = 自动：有 checkpointer 就启用 HITL（confirm_gate 调 interrupt），
    没有就用非 HITL 的只拦停 gate。这样 46 个测试调用点不必补 checkpointer，单轮评测也
    保持旧行为；生产 HTTP 与跨轮评测有 saver，自动启用。`hitl=True` 但无 checkpointer
    时显式 `ValueError`：interrupt() 的恢复依赖 checkpoint，不挂 saver 的 HITL 图会得到
    一个不可恢复的暂停（Day 13 N-2）。`execute_approved` 节点只在 HITL 图里存在。

    `model` 不传时取 `settings.llm_model`，这是 `LLM_MODEL` 配置项的第一个消费方。

    `trace` / `observability_factory` 都有关键字默认值，既有调用点不需要改：
    - `trace` 注入后，会 emit 的节点把事件写进这个收集器；为 None 时节点回落到
      `current_trace()` 的请求级 ContextVar（生产 HTTP 用这条路径）。
    - `observability_factory` 本身不被图消费，只挂在编译结果的
      `_smartops_observability_factory` 属性上，供 API 路由（C 线）在请求结束后
      用它持久化事件。不改变图类型与行为。
    """
    enable_hitl = (checkpointer is not None) if hitl is None else hitl
    if enable_hitl and checkpointer is None:
        raise ValueError(
            "HITL 需要 checkpointer：interrupt() 的恢复依赖 checkpoint；"
            "无 checkpointer 会得到一个不可恢复的暂停"
        )

    resolved_model = model or get_settings().llm_model

    async def recall_long_term(user_id: str) -> list[dict[str, Any]]:
        """turn_start 的长期记忆读取入口：经 Service 读该用户全部记忆。

        放在组合根而不是节点里：节点只接收可注入的 `recall_long_term`，测试能替换它、
        也不必在 nodes.py import Service/DB。读取失败由 turn_start fail-open（空列表），
        不把记忆故障升级成整轮失败。
        """
        async with session_factory() as session:
            memories = await memory_service.recall_preference(session, user_id)
        return [memory_payload(memory) for memory in memories]

    graph: StateGraph[AgentState, Any, Any, AgentState] = StateGraph(AgentState)
    graph.add_node("turn_start", make_turn_start_node(recall_long_term))
    graph.add_node("intent", make_intent_node(llm, resolved_model, trace=trace))
    graph.add_node("planner", make_planner_node())
    graph.add_node("risk_check", make_risk_check_node())
    if enable_hitl:
        graph.add_node("confirm_gate", make_hitl_confirm_gate_node())
        # 只挂 HITL 图：没有 interrupt/resume 时提案没有意义，非 HITL 图保持旧拦停。
        graph.add_node(
            "propose_control",
            make_propose_control_node(llm, resolved_model, trace=trace),
        )
        graph.add_node(
            "execute_approved",
            make_execute_approved_node(
                session_factory, retriever_provider, rewriter=rewriter, trace=trace
            ),
        )
    else:
        graph.add_node("confirm_gate", make_confirm_gate_node())
    graph.add_node("executor", make_executor_node(
        llm, resolved_model, session_factory, retriever_provider,
        rewriter=rewriter, trace=trace,
    ))
    graph.add_node("analysis", make_analysis_node(llm, resolved_model, trace=trace))
    graph.add_node("turn_end", make_turn_end_node())

    # turn_start 是每轮唯一入口：带 checkpointer 跑多轮时，继承的脏值在这里归零，
    # 调用方只需要给 user_input。为什么是节点不是别的方案，见 nodes.make_turn_start_node。
    graph.add_edge(START, "turn_start")
    graph.add_edge("turn_start", "intent")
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
    if enable_hitl:
        graph.add_conditional_edges(
            "risk_check",
            route_after_risk_check_hitl,
            {
                "executor": "executor",
                "confirm_gate": "confirm_gate",
                "propose_control": "propose_control",
            },
        )
        graph.add_edge("propose_control", "confirm_gate")
    else:
        graph.add_conditional_edges(
            "risk_check",
            route_after_risk_check,
            {"executor": "executor", "confirm_gate": "confirm_gate"},
        )
    graph.add_conditional_edges(
        "executor",
        route_after_executor,
        {"executor": "executor", "confirm_gate": "confirm_gate", "analysis": "analysis"},
    )
    if enable_hitl:
        # 闸门只允许去"专用执行节点"或"直接分析"；永远不能回模型驱动的 executor。
        graph.add_conditional_edges(
            "confirm_gate",
            route_after_confirm_gate,
            {"analysis": "analysis", "execute_approved": "execute_approved"},
        )
        graph.add_edge("execute_approved", "analysis")
    else:
        graph.add_edge("confirm_gate", "analysis")
    # 记忆的入册在 analysis 之后独立成节点：三处返回值合并写 history 是静默隐患
    # （Step 2 案 C 被否的同一理由），这里一处写入。
    graph.add_edge("analysis", "turn_end")
    graph.add_edge("turn_end", END)

    # with_config 把 recursion_limit 绑进图本身：调用方忘记传 config 也仍有兜底，
    # 而 LangGraph 的默认值（10007）在这个量级上等同于没有兜底。
    compiled = graph.compile(checkpointer=checkpointer).with_config(
        {"recursion_limit": RECURSION_LIMIT}
    )
    # C 线路由用 getattr 读取；属性只承载"请求结束后该往哪个库写事件"，
    # 不参与图拓扑/路由，所以不改变图类型或行为。
    setattr(compiled, "_smartops_observability_factory", observability_factory)
    return compiled


async def resume_agent(
    graph: CompiledStateGraph, config: dict, decision: dict[str, Any]
) -> dict[str, Any]:
    """把人工决定送回暂停的图。

    `Command` 只出现在 Agent 层；HTTP 路由只传普通 dict，不 import 框架类型。
    """
    return await graph.ainvoke(Command(resume=decision), config)
