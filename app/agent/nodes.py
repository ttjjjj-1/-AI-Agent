"""Agent 节点：读 state → 决定做什么 → 调 Tool/LLM → 写回 state。

本模块**不写业务规则**（统计口径、状态语义全在 Service），也**不 import
app.core.database / openai**：LLM 客户端、会话工厂、模型名一律由 build_agent_graph
注入。SDK 的响应字段形状只在 app/core/llm.py 里出现，这里只看见 ToolCallResult。
"""

import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import Any, Literal, Sequence

from langgraph.types import interrupt
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.prompts import (
    ANALYSIS_SYSTEM_PROMPT,
    INTENT_SYSTEM_PROMPT,
    PROPOSE_CONTROL_PROMPT,
    TOOL_SYSTEM_PROMPT,
)
from app.agent.state import (
    MAX_TOOL_ROUNDS,
    TOOL_INPUT_KEYS,
    TURN_BOUNDARY_KEYS,
    AgentState,
    ToolInputMalformedError,
    this_turn,
    turn_start_index,
)
from app.core.llm import ToolTurn, chat_meta, chat_with_tools
from app.observability.assistant_content import record_assistant_content
from app.observability.trace_store import TraceEvent, TraceStore, current_trace
from app.tools.registry import TOOL_SCHEMAS, ToolSpec, resolve

# `knowledge_query` / `work_order_query` 必须进只读集合，只加进 KNOWN_INTENTS 没有用：
# planner 对不在 READ_ONLY_INTENTS / HIGH_RISK_INTENTS 里的意图一律走 `{"plan": []}`
# 那条出口（"没有可执行的意图"），executor 根本不会被调用——那等于加了一个"能被识别、
# 但识别完就死"的枚举值（docs/rag-design.md §14.2）。
READ_ONLY_INTENTS = frozenset(
    {"device_health_summary", "knowledge_query", "work_order_query"}
)
HIGH_RISK_INTENTS = frozenset({"device_control", "threshold_change"})
KNOWN_INTENTS = READ_ONLY_INTENTS | HIGH_RISK_INTENTS | {"unknown"}

# Day 6 起 plan 的语义是"执行许可标记"，不再是步骤清单：executor 改由模型决定
# 调哪个工具，planner 只回答"这一轮允不允许尝试工具"。
TOOL_PERMISSION = "tool_attempt"

# HITL 意图级提议只允许这一个工具；提案不是执行，entry 的 round 用 0（tool_round
# 仍然只统计 executor 访问次数，不能把提案混进轮数）。
PROPOSAL_TOOL = "simulated_device_control"
PROPOSAL_ROUND = 0

NodeFn = Callable[[AgentState], Awaitable[dict[str, Any]]]

# tool_inputs 每条记录的 status，route_after_executor 靠它判断要不要再来一轮
EXECUTED = "executed"
REJECTED = "rejected_args"
FAILED = "failed"
BLOCKED = "blocked"

# approval.status 的取值。和 tool_inputs.status 刻意分开命名：前者是"人工决定走到哪一步"，
# 后者是"这次工具调用发生了什么"，同名会让两个判据看起来一样。
APPROVAL_APPROVED = "approved"
APPROVAL_EXECUTED = "executed"
APPROVAL_FAILED = "failed"
APPROVAL_REJECTED = "rejected"
APPROVAL_CANCELLED = "cancelled"
APPROVAL_INVALID = "invalid"

PENDING_APPROVAL_TYPE = "high_risk_approval"


def _emit(trace: TraceStore | None, event: TraceEvent) -> None:
    """记录一条可观测性事件。

    `trace` 是构图时显式注入的收集器（测试/单次 run 用）；为 None 时回落到
    `current_trace()` 的请求级 ContextVar——这样生产 HTTP 不用改 57 个调用点也能
    按请求隔离事件。两者都没有时是 NoopTrace，零副作用。
    """
    (trace or current_trace()).record(event)


class HitlDecision(BaseModel):
    """人工决定。这是**不可信输入**：HTTP 端点先校验，闸门在节点里再校验一次。"""

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    decision: Literal["approve", "reject", "cancel"]
    operator: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=500)


def _make_approval_id(tool: str, call_id: str, args_raw: str) -> str:
    """把"批准的是哪一条调用"绑成一个确定性标识。

    刻意用确定性哈希而不是随机 uuid：confirm_gate 在 resume 时会整节点重跑；
    随机 id 第二次就会变，人工看到的和恢复时校验的永远对不上。
    """
    payload = f"{tool}\x1f{call_id}\x1f{args_raw}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:32]


class RetrieverNotConfigured(RuntimeError):
    """组合根忘传 `retriever_provider` 时的专用异常。

    类名就是给人看的原因：executor 的失败留痕只记异常类型名（脱敏规则见
    `_failure_detail`），所以这个名字必须自己把话说完。

    刻意**不返回** `{"results": [], "note": "检索未装配"}`：那会让分析节点拿着一个空
    召回理直气壮地说出"知识库中未找到"——一句听起来合理的假话，而真实原因是装配漏了。
    状态记 FAILED 才是可归因的形态（docs/rag-design.md §14.8 R3）。
    """


# history 条目的 history_status。"failed" = 本轮出现过失败记录（含恢复过的失败轮），
# 判定只读本轮 errors 切片——见 docs/memory-design.md §2.1 的单列纪律。
HISTORY_OK = "ok"
HISTORY_FAILED = "failed"

# 送进提示词的最近轮数。校准用触发条件、不写日期：模型重复问已问过的问题、
# 或 history 长度影响 latency/token 时再上调（docs/memory-design.md §2.1）。
MEMORY_WINDOW = 5


def _restated(state: AgentState, key: str) -> list[Any]:
    """LangGraph 对无 reducer 的字段是"最后写入者胜"，追加前必须把旧值取全。"""
    return list(state.get(key, []))  # type: ignore[arg-type]


def _history_window(state: AgentState) -> list[dict]:
    """最近 MEMORY_WINDOW 轮问答，供提示词消费；字段本身全量留存（审计）。"""
    return list(state.get("history", []))[-MEMORY_WINDOW:]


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


def make_turn_start_node(
    recall_long_term: Callable[[str], Awaitable[list[dict]]] | None = None,
) -> NodeFn:
    """每轮入口：归零单轮字段、刷新长期记忆、重算回合边界。

    为什么是独立节点而不是调用方自己重置（Day 9 Step 2 选案 B）：重置规则收进图内
    才能单点维护、被测试钉住（拓扑测试 + 返回键守卫见 tests/）；为什么不是并进
    intent：intent 有三个返回点，重置合并进去后"哪些键归谁"会变成静默约定。

    归零 intent / device_id / plan / risk_level / tool_round / approval；刷新
    long_term_memory（会话级，不是归零：由注入的 `recall_long_term` 从 user_memory
    读该用户全部记忆；读取失败时 fail-open 为空列表，不让记忆故障拖垮整轮）。
    四个累积 list（tool_calls / tool_inputs / observations / errors）刻意不重置——
    截取由 turn_boundaries 完成。前六个是"归零"，long_term_memory 是"刷新"，
    turn_boundaries 是"重算"；三者性质不同，不能混写。
    """

    async def turn_start_node(state: AgentState) -> dict[str, Any]:
        long_term_memory: list[dict] = []
        user_id = state.get("user_id")
        if user_id and recall_long_term is not None:
            try:
                long_term_memory = await recall_long_term(user_id)
            except Exception:
                # 记忆不是本轮主流程的硬依赖；读取失败时按"没有记忆"继续，
                # 由 analysis 如实说明，而不是让整轮失败。
                long_term_memory = []
        return {
            "intent": None,
            "device_id": None,
            "plan": [],
            "risk_level": None,
            "tool_round": 0,
            "approval": None,
            "long_term_memory": long_term_memory,
            "turn_boundaries": {key: len(state.get(key, [])) for key in TURN_BOUNDARY_KEYS},
        }

    return turn_start_node


def make_intent_node(
    llm: Any, model: str, *, trace: TraceStore | None = None
) -> NodeFn:
    async def intent_node(state: AgentState) -> dict[str, Any]:
        try:
            # 记忆的消费点 1：最近几轮问答进提示词（指代消解的唯一信息来源）。
            # 没有历史时保持"原样问题"——单轮请求与记忆引入前逐字节一致。
            window = _history_window(state)
            user_prompt: str = state["user_input"]
            if window:
                user_prompt = json.dumps(
                    {"history": window, "user_input": user_prompt}, ensure_ascii=False
                )
            meta = await chat_meta(
                llm, system=INTENT_SYSTEM_PROMPT, user=user_prompt, model=model
            )
            record_assistant_content("intent", meta.content)
            # 先记事件再解析：JSON 解析失败也要留下"这次模型调用发生过"。
            _emit(
                trace,
                TraceEvent(
                    type="llm_call",
                    node="intent",
                    latency_ms=meta.latency_ms,
                    prompt_tokens=meta.prompt_tokens,
                    completion_tokens=meta.completion_tokens,
                    finish_reason=meta.finish_reason,
                    payload={
                        "purpose": "intent",
                        "model": model,
                        "content_chars": len(meta.content),
                    },
                ),
            )
            parsed = _parse_json_object(meta.content)
        except Exception as exc:
            # 模型不可用或输出不是 JSON：不崩、不猜，写进 errors 让路由改道。
            # 只记异常类型名：SDK 的异常文本可能带请求 URL 等信息，不进 state。
            return {
                "intent": None,
                "errors": _restated(state, "errors") + [f"意图识别失败：{type(exc).__name__}"],
            }
        name = parsed.get("intent")
        if name not in KNOWN_INTENTS:
            return {
                "intent": None,
                "errors": _restated(state, "errors") + [f"未授权的意图：{name}"],
            }
        return {"intent": name, "device_id": _parse_device_id(parsed.get("device_id"))}

    return intent_node


def make_planner_node() -> NodeFn:
    """规则映射：只决定"允不允许尝试工具"，不排步骤、不用 LLM。

    Day 6 起不再要求 device_id 已解析出来——模型现在可以自己调 get_device_by_code
    把编号换成 ID，所以"没有数字 ID"不再是拒绝执行的理由。
    """

    async def planner_node(state: AgentState) -> dict[str, Any]:
        intent = state.get("intent")
        errors = _restated(state, "errors")
        if intent in READ_ONLY_INTENTS:
            return {"plan": [TOOL_PERMISSION], "errors": errors}
        if intent in HIGH_RISK_INTENTS:
            # 步骤名沿用意图名：它不在 registry 里，Risk Check 也应在前面拦住。
            return {"plan": [intent], "errors": errors}
        return {"plan": [], "errors": errors + ["没有可执行的意图"]}

    return planner_node


def make_risk_check_node() -> NodeFn:
    """第一道风险门：按意图判定。executor 里还有第二道（按工具判定）。"""

    async def risk_check_node(state: AgentState) -> dict[str, Any]:
        risk = "high" if state.get("intent") in HIGH_RISK_INTENTS else "low"
        return {"risk_level": risk}

    return risk_check_node


def _proposal_brief(state: AgentState) -> str:
    """只给提议模型最少的信息：问题、意图、已解析的数字 ID。

    刻意不喂 observations / 工具结果 / 长期记忆：提议是高风险审批的输入，
    不能被设备数据、记忆或历史里的“指令”带偏（G-14）。
    """
    return json.dumps(
        {
            "user_input": state["user_input"],
            "intent": state.get("intent"),
            "device_id": state.get("device_id"),
        },
        ensure_ascii=False,
    )


def make_propose_control_node(
    llm: Any, model: str, *, trace: TraceStore | None = None
) -> NodeFn:
    """HITL 意图级提案：只让模型生成一条模拟控制调用，不执行它。

    只挂 HITL 图。非 HITL 图没有 confirm_gate 的 interrupt/resume，提案没有意义，
    因此保持旧的“高风险只拦停”。提案节点：
    - 只暴露 `simulated_device_control` 一个工具；
    - 必须恰好收到一条合法调用，且 device_id 与 intent 解析出的数字 ID 一致；
    - 合法时只追加一条 BLOCKED 的 tool_inputs 条目，交给 confirm_gate 暂停；
    - 任何不合格（无调用、多调用、工具名不对、参数非法、ID 不一致）都 fail-closed：
      不写 tool_inputs、不产生 pending，由 confirm_gate 写拦停说明。
    """

    async def propose_control_node(state: AgentState) -> dict[str, Any]:
        if state.get("intent") != "device_control":
            return {}
        spec = resolve(PROPOSAL_TOOL)
        if spec is None or spec.risk != "high":
            return {}
        try:
            result = await chat_with_tools(
                llm,
                system=PROPOSE_CONTROL_PROMPT,
                user=_proposal_brief(state),
                tools=[spec.as_openai_tool()],
                model=model,
            )
        except Exception:
            # 提议失败不升级成执行错误；confirm_gate 会写“需要人工确认”的拦停说明。
            return {}
        record_assistant_content("propose_control", result.content)
        calls = result.tool_calls
        _emit(
            trace,
            TraceEvent(
                type="llm_call",
                node="propose_control",
                round=PROPOSAL_ROUND,
                latency_ms=result.latency_ms,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                finish_reason=result.finish_reason,
                payload={
                    "purpose": "proposal",
                    "model": model,
                    "requested_tools": len(calls),
                },
            ),
        )
        if len(calls) != 1:
            return {}
        call = calls[0]
        if call.name != PROPOSAL_TOOL:
            return {}
        try:
            params = spec.params_model.model_validate(json.loads(call.arguments))
        except Exception:
            return {}
        if state.get("device_id") is None or params.device_id != state.get("device_id"):
            return {}
        # 只有**合格**提议才留两条事件：它既是一次工具请求，也必然被高风险闸门拦下。
        _emit(
            trace,
            TraceEvent(
                type="tool_requested",
                node="propose_control",
                round=PROPOSAL_ROUND,
                tool=call.name,
                call_id=call.call_id,
                payload={"source": "proposal"},
            ),
        )
        _emit(
            trace,
            TraceEvent(
                type="tool_gated",
                node="propose_control",
                round=PROPOSAL_ROUND,
                tool=call.name,
                call_id=call.call_id,
                status="blocked",
                payload={"source": "proposal"},
            ),
        )
        entry = {
            "round": PROPOSAL_ROUND,
            "call_id": call.call_id,
            "tool": PROPOSAL_TOOL,
            "args_raw": call.arguments,
            "status": BLOCKED,
            "result": "等待人工确认，未执行",
        }
        return {
            "tool_inputs": _restated(state, "tool_inputs") + [entry],
            "observations": _restated(state, "observations")
            + [f"{PROPOSAL_TOOL} 属高风险，已生成提议，等待人工确认"],
        }

    return propose_control_node


def _gate_subject(state: AgentState) -> str:
    blocked = [
        entry.get("tool")
        for entry in this_turn(state, "tool_inputs")
        if entry.get("status") == BLOCKED
    ]
    return ", ".join(str(name) for name in blocked if name) or ", ".join(
        state.get("plan") or []
    ) or str(state.get("intent"))


def _gate_note(state: AgentState) -> str:
    return (
        f"高风险或未授权的操作（{_gate_subject(state)}）已被风险检查拦下：需要人工确认后才能执行，"
        "本轮未调用任何工具。"
    )


def make_confirm_gate_node() -> NodeFn:
    """非 HITL 的闸门：不调用任何 Tool、不写任何数据，只留一条拦停说明。

    有 checkpointer 时用下面的 `make_hitl_confirm_gate_node`；这个工厂保留给
    "不带 interrupt 的图"（46 个既有测试调用点、单轮评测），行为与今天一致。
    """

    async def confirm_gate_node(state: AgentState) -> dict[str, Any]:
        return {"observations": _restated(state, "observations") + [_gate_note(state)]}

    return confirm_gate_node


def _select_pending_call(
    state: AgentState,
) -> tuple[dict[str, Any] | None, BaseModel | None, str | None]:
    """在本轮 blocked 条目里找第一条**可批准**的高风险调用。

    未注册工具永远不可批准：`resolve()` 返回 None 就跳过。参数不合法的调用也不
    提交给人工——让人批准一条注定执行失败的调用没有意义；直接记错误、走分析。
    """
    for entry in this_turn(state, "tool_inputs"):
        if entry.get("status") != BLOCKED:
            continue
        tool = entry.get("tool")
        call_id = entry.get("call_id")
        args_raw = entry.get("args_raw")
        if not isinstance(tool, str) or not isinstance(call_id, str) or not isinstance(args_raw, str):
            continue
        spec = resolve(tool)
        if spec is None or spec.risk != "high":
            continue
        try:
            params = spec.params_model.model_validate(json.loads(args_raw))
        except Exception:
            return None, None, "高风险调用的参数不合法，无法提交人工确认"
        return entry, params, None
    return None, None, None


def _build_pending_payload(
    state: AgentState, entry: dict[str, Any], params: BaseModel
) -> dict[str, Any]:
    """从**持久化的 blocked 条目**构造 pending；不带随机数、不带时间。"""
    tool = str(entry["tool"])
    call_id = str(entry["call_id"])
    args_raw = str(entry["args_raw"])
    args = params.model_dump(mode="json")
    others = [
        str(other.get("tool"))
        for other in this_turn(state, "tool_inputs")
        if other.get("status") == BLOCKED
        and other.get("call_id") != call_id
        and other.get("tool")
    ]
    summary = f"高风险操作 {tool}，参数 {json.dumps(args, ensure_ascii=False)}"
    if others:
        summary += f"；同一轮另有未提交的调用：{', '.join(others)}"
    return {
        "type": PENDING_APPROVAL_TYPE,
        "approval_id": _make_approval_id(tool, call_id, args_raw),
        "tool": tool,
        "call_id": call_id,
        "args": args,
        "args_raw": args_raw,
        "risk": "high",
        "summary": summary,
        "message": "高风险操作需要人工确认；批准后只会执行下列这一条调用，不会执行同一轮里的其它调用。",
    }


def _validate_decision(raw: Any, expected_id: str) -> HitlDecision | None:
    try:
        decision = HitlDecision.model_validate(raw)
    except Exception:
        return None
    return decision if decision.approval_id == expected_id else None


def make_hitl_confirm_gate_node() -> NodeFn:
    """HITL 闸门：零副作用，只读 state + 调用 interrupt()。

    resume 会让整个节点从头重跑（docs/hitl-design.md §4.2），所以这里不能读库、
    不能调 Tool、不能写外部状态；pending 载荷必须由已持久化的 blocked 条目确定性构造。
    """

    async def hitl_confirm_gate_node(state: AgentState) -> dict[str, Any]:
        entry, params, invalid = _select_pending_call(state)
        if invalid is not None:
            return {"errors": _restated(state, "errors") + [invalid]}
        if entry is None:
            return {
                "observations": _restated(state, "observations") + [_gate_note(state)]
            }

        pending = _build_pending_payload(state, entry, params)
        decision = _validate_decision(interrupt(pending), pending["approval_id"])
        if decision is None:
            approval = {
                "approval_id": pending["approval_id"],
                "tool": pending["tool"],
                "call_id": pending["call_id"],
                "args_raw": pending["args_raw"],
                "decision": None,
                "status": APPROVAL_INVALID,
                "operator": None,
                "comment": None,
            }
            return {
                "approval": approval,
                "errors": _restated(state, "errors")
                + ["人工确认结果不合法或与待确认请求不匹配，未执行"],
            }

        status = {
            "approve": APPROVAL_APPROVED,
            "reject": APPROVAL_REJECTED,
            "cancel": APPROVAL_CANCELLED,
        }[decision.decision]
        note = {
            "approve": "人工确认已通过，准备执行。",
            "reject": "人工确认未通过，操作未执行。",
            "cancel": "操作已取消，未执行。",
        }[decision.decision]
        approval = {
            "approval_id": pending["approval_id"],
            "tool": pending["tool"],
            "call_id": pending["call_id"],
            "args_raw": pending["args_raw"],
            "decision": decision.decision,
            "status": status,
            "operator": decision.operator,
            "comment": decision.comment,
        }
        return {
            "approval": approval,
            "observations": _restated(state, "observations") + [note],
        }

    return hitl_confirm_gate_node


def _task_brief(state: AgentState) -> str:
    return json.dumps(
        {
            "user_input": state["user_input"],
            "user_id": state.get("user_id"),
            "long_term_memory": state.get("long_term_memory", []),
            "intent": state.get("intent"),
            "device_id": state.get("device_id"),
        },
        ensure_ascii=False,
    )


def _turns_from_state(state: AgentState) -> list[ToolTurn]:
    """从 tool_inputs 重建已发生的工具往返——只重建**本回合切片**。

    跨轮上下文走 history（显式入册的问答）；上一轮的原始工具记录不再回喂
    （缺口 2 的修法，docs/memory-design.md §4）——模型对自身行为的认知
    只应包含本回合真实发生的事。

    刻意不新增 messages 字段：State 保持全可序列化、可逐字段断言，也不把框架的
    消息类型拖进来。

    五个键都是必填。原先用 .get(key, 默认) 会让任何键名写错静默退化成空壳
    （缺 round 变 0、缺 args_raw 变 ""），那条空壳会被当作真实历史发给模型——
    模型于是去圆一个从没发生过的调用。契约破坏就该在这里炸。索引是切片内位置。
    """
    turns: list[ToolTurn] = []
    for index, entry in enumerate(this_turn(state, "tool_inputs")):
        missing = [key for key in TOOL_INPUT_KEYS if key not in entry]
        if missing:
            raise ToolInputMalformedError(
                f"tool_inputs[{index}] (round={entry.get('round')!r}, "
                f"call_id={entry.get('call_id')!r}) 缺少契约要求的键: {', '.join(missing)}"
            )
        turns.append(
            ToolTurn(
                round_no=entry["round"],
                call_id=entry["call_id"],
                name=entry["tool"],
                arguments=entry["args_raw"],
                result=entry["result"],
            )
        )
    return turns


def _failure_detail(exc: Exception) -> str:
    """回喂给模型的失败原因，按异常类型分级。

    - ValidationError：给字段级 `loc: msg`。这是模型唯一能据此自我纠正的信息，
      且只含字段名与规则文本，不含任何服务端内容。
    - 其它异常：只给类型名。沿用既有脱敏规则——驱动与 SDK 的异常文本可能带
      连接信息，宁可让模型少知道一点。

    刻意不用 str(exc)：pydantic 会附上 input_value=...，那是模型自己给的值，
    回喂等于把它的话抄回去，白占上下文。
    """
    if not isinstance(exc, ValidationError):
        return type(exc).__name__
    errors = exc.errors()
    parts = [
        f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: {error['msg']}"
        for error in errors[:3]
    ]
    if len(errors) > 3:
        parts.append(f"（另有 {len(errors) - 3} 项未列出）")
    return "; ".join(parts)


def _acted_in_round(entries: list[dict], round_no: int) -> bool:
    return any(entry.get("round") == round_no for entry in entries)


def _executed_in_round(entries: list[dict], round_no: int) -> bool:
    return any(
        entry.get("round") == round_no and entry.get("status") == EXECUTED
        for entry in entries
    )


def _stalled_at(entries: list[dict], round_no: int) -> bool:
    """连续两轮都没能成功执行任何工具 → 不该再给第三次机会。

    判据只有一份：executor 用它写 errors，路由用它决定停不停。分成两份的话，
    迟早会出现"错误说停了、路由还在循环"。
    """
    return (
        round_no >= 2
        and _acted_in_round(entries, round_no)
        and not _executed_in_round(entries, round_no)
        and not _executed_in_round(entries, round_no - 1)
    )


async def _resolve_deps(
    spec: ToolSpec,
    session_factory: Callable[[], Any],
    retriever_provider: Callable[[], Awaitable[Any]] | None,
    user_id: str | None,
    history: Sequence[dict[str, Any]] | None = None,
    rewriter: Any | None = None,
) -> dict[str, Any]:
    """按注册表的声明注入执行期依赖；没声明的不注，未知名字当场报错。

    未知依赖名 raise 而不是忽略，和 `app/rag/retriever.py` 拒绝未知过滤键是同一条
    理由：忽略的失败形状是"结果看起来正常"，属于最难归因的那一类。

    `user_id` 只来自 AgentState（会话级），不是模型参数；记忆 Tool 靠它把数据
    限定在当前用户命名空间，模型无法通过工具参数指定别人的身份（G-13）。

    `history` 与 `rewriter` 是 Day 22 加的：前者同样只来自 AgentState；后者由组合根
    装配。未装配改写器时注入 None（工具如实记 `rewriter_unconfigured`）——改写是增强，
    不为它升级成"检索不可用"。
    """
    out: dict[str, Any] = {}
    for name in spec.deps:
        if name == "session_factory":
            out["session_factory"] = session_factory
        elif name == "retriever":
            if retriever_provider is None:
                raise RetrieverNotConfigured("组合根未装配 retriever_provider")
            out["retriever"] = await retriever_provider()
        elif name == "user_id":
            out["user_id"] = user_id
        elif name == "history":
            out["history"] = list(history or [])
        elif name == "rewriter":
            out["rewriter"] = rewriter
        else:
            raise RuntimeError(f"工具 {spec.name} 声明了未知依赖 {name!r}")
    return out


async def _execute_tool_call(
    *,
    spec: ToolSpec,
    call_id: str,
    args_raw: str,
    round_no: int,
    session_factory: Callable[[], Any],
    retriever_provider: Callable[[], Awaitable[Any]] | None,
    user_id: str | None,
    history: Sequence[dict[str, Any]] | None = None,
    rewriter: Any | None = None,
    trace: TraceStore | None = None,
    node: str = "executor",
) -> tuple[dict[str, Any], str, str | None]:
    """参数校验 + 依赖注入 + 执行 + 六键 entry；**不含授权判定**。

    executor 与 execute_approved 共用这一份：approved 路径不能再写一套"看起来差不多"
    的校验/注入，否则迟早出现"executor 会拦、approved 不拦"的漂移。
    返回 (entry, observation, error)；entry.status ∈ {EXECUTED, REJECTED, FAILED}。

    `trace` / `node` 只用于可观测性：三条结果分支都记一条 tool_executed，
    不改变 entry 内容、返回值或异常语义。
    """
    entry: dict[str, Any] = {
        "round": round_no,
        "call_id": call_id,
        "tool": spec.name,
        "args_raw": args_raw,
    }

    def emit_executed() -> None:
        _emit(
            trace,
            TraceEvent(
                type="tool_executed",
                node=node,
                round=round_no,
                tool=spec.name,
                call_id=call_id,
                status=entry["status"],
                result_bytes=len(str(entry["result"])),
                payload={"source": node},
            ),
        )

    try:
        params = spec.params_model.model_validate(json.loads(args_raw))
    except Exception as exc:
        entry.update(status=REJECTED, result=f"参数不合法：{_failure_detail(exc)}")
        emit_executed()
        return (
            entry,
            f"{spec.name} 参数被拒绝，未执行",
            f"{spec.name} 参数不合法：{type(exc).__name__}",
        )

    try:
        injected = await _resolve_deps(
            spec, session_factory, retriever_provider, user_id, history, rewriter
        )
        payload = await spec.fn(**params.model_dump(), **injected)
    except Exception as exc:
        entry.update(status=FAILED, result=f"执行失败：{_failure_detail(exc)}")
        emit_executed()
        return entry, f"{spec.name} 执行失败", f"{spec.name} 失败：{type(exc).__name__}"

    rendered = json.dumps(payload, ensure_ascii=False)
    entry.update(status=EXECUTED, result=rendered)
    emit_executed()
    return entry, f"{spec.name} 结果：{rendered}", None


def make_executor_node(
    llm: Any,
    model: str,
    session_factory: Callable[[], Any],
    retriever_provider: Callable[[], Awaitable[Any]] | None = None,
    *,
    rewriter: Any | None = None,
    trace: TraceStore | None = None,
) -> NodeFn:
    """执行器：模型决定调哪个工具，这里负责授权判定、风险判定与留痕。

    顺序不能换：先 resolve（注册表=唯一授权来源）→ 再 risk → 然后才把参数校验、
    依赖注入与执行交给共用 `_execute_tool_call`。任何一步不过就留痕并跳过，绝不
    "顺手执行"。

    `retriever_provider` 是**惰性**的检索装配入口：只有当某个工具的 `deps` 声明了
    `retriever` 时才 await 它。建一次索引要编码整份语料，为一轮用不到检索的普通问答
    预付这笔成本既慢又花钱。给默认值 `None` 而不必填：`build_agent_graph` 有 46 个测试
    调用点，必填等于全改一遍；代价由一条 AST 守卫 + 一条 FAILED 测试兜住（§14.8 R3）。
    """

    async def executor_node(state: AgentState) -> dict[str, Any]:
        round_no = state.get("tool_round", 0) + 1
        # 本地列表是全量（审计要保留旧记录），而"本轮"判定只许看切片——
        # 起点之后的条目才是本轮追加的。
        this_turn_start = turn_start_index(state, "tool_inputs")
        observations = _restated(state, "observations")
        tool_calls = _restated(state, "tool_calls")
        tool_inputs = _restated(state, "tool_inputs")
        errors = _restated(state, "errors")
        risk_level = state.get("risk_level")

        result = await chat_with_tools(
            llm,
            system=TOOL_SYSTEM_PROMPT,
            user=_task_brief(state),
            tools=TOOL_SCHEMAS,
            model=model,
            turns=_turns_from_state(state),
        )
        record_assistant_content("executor", result.content)
        calls = result.tool_calls
        _emit(
            trace,
            TraceEvent(
                type="llm_call",
                node="executor",
                round=round_no,
                latency_ms=result.latency_ms,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                finish_reason=result.finish_reason,
                payload={
                    "purpose": "tool",
                    "model": model,
                    "requested_tools": len(calls),
                },
            ),
        )

        acted = False
        for call in calls:
            acted = True
            _emit(
                trace,
                TraceEvent(
                    type="tool_requested",
                    node="executor",
                    round=round_no,
                    tool=call.name,
                    call_id=call.call_id,
                    payload={"source": "executor"},
                ),
            )
            entry: dict[str, Any] = {
                "round": round_no,
                "call_id": call.call_id,
                "tool": call.name,
                "args_raw": call.arguments,
            }
            spec = resolve(call.name)
            if spec is None:
                # 模型点名了一个不存在的工具：按高风险处理，交给闸门留痕。
                entry.update(status=BLOCKED, result="未注册的工具，未执行")
                tool_inputs = tool_inputs + [entry]
                errors = errors + [f"模型请求了未注册的工具：{call.name}"]
                risk_level = "high"
                _emit(
                    trace,
                    TraceEvent(
                        type="tool_gated",
                        node="executor",
                        round=round_no,
                        tool=call.name,
                        call_id=call.call_id,
                        status="blocked",
                        payload={"source": "executor", "reason": "unknown_tool"},
                    ),
                )
                continue
            if spec.risk == "high":
                # 等待确认不是失败：写 blocked 条目与 observation，不写 errors。
                # 否则批准并成功执行后，answer_status / history_status 仍会被旧错误判成 failed。
                entry.update(status=BLOCKED, result="等待人工确认，未执行")
                tool_inputs = tool_inputs + [entry]
                observations = observations + [f"{call.name} 属高风险，已暂停等待人工确认"]
                risk_level = "high"
                _emit(
                    trace,
                    TraceEvent(
                        type="tool_gated",
                        node="executor",
                        round=round_no,
                        tool=call.name,
                        call_id=call.call_id,
                        status="blocked",
                        payload={"source": "executor", "reason": "high_risk"},
                    ),
                )
                continue

            tool_calls = tool_calls + [call.name]
            result_entry, observation, error = await _execute_tool_call(
                spec=spec,
                call_id=call.call_id,
                args_raw=call.arguments,
                round_no=round_no,
                session_factory=session_factory,
                retriever_provider=retriever_provider,
                user_id=state.get("user_id"),
                history=_history_window(state),
                rewriter=rewriter,
                trace=trace,
                node="executor",
            )
            tool_inputs = tool_inputs + [result_entry]
            observations = observations + [observation]
            if error is not None:
                errors = errors + [error]

        if acted and _stalled_at(tool_inputs[this_turn_start:], round_no):
            errors = errors + [
                f"连续两轮（{round_no - 1}-{round_no}）未成功执行任何工具，停止继续尝试"
            ]
        elif acted and round_no >= MAX_TOOL_ROUNDS:
            errors = errors + [
                f"已达工具调用轮数上限（MAX_TOOL_ROUNDS={MAX_TOOL_ROUNDS}），停止继续"
            ]

        return {
            "tool_round": round_no,
            "observations": observations,
            "tool_calls": tool_calls,
            "tool_inputs": tool_inputs,
            "errors": errors,
            "risk_level": risk_level,
        }

    return executor_node


def make_execute_approved_node(
    session_factory: Callable[[], Any],
    retriever_provider: Callable[[], Awaitable[Any]] | None = None,
    *,
    rewriter: Any | None = None,
    trace: TraceStore | None = None,
) -> NodeFn:
    """执行人工批准的那一条 blocked 调用；不调用 LLM，也不回到 executor。

    执行源是 checkpoint 里的 blocked 条目（tool / call_id / args_raw），不是 resume
    请求体。resume 体只表达"同意/拒绝/取消"，不能改参数。
    """

    async def execute_approved_node(state: AgentState) -> dict[str, Any]:
        approval = dict(state.get("approval") or {})
        if approval.get("status") != APPROVAL_APPROVED:
            return {
                "errors": _restated(state, "errors") + ["没有可执行的人工批准，未执行"]
            }

        tool = approval.get("tool")
        call_id = approval.get("call_id")
        args_raw = approval.get("args_raw")
        if not (
            isinstance(tool, str)
            and isinstance(call_id, str)
            and isinstance(args_raw, str)
            and approval.get("approval_id") == _make_approval_id(tool, call_id, args_raw)
        ):
            approval["status"] = APPROVAL_FAILED
            return {
                "approval": approval,
                "errors": _restated(state, "errors")
                + ["人工批准的执行目标已不存在或不匹配，未执行"],
            }

        blocked_entry = next(
            (
                entry
                for entry in this_turn(state, "tool_inputs")
                if entry.get("status") == BLOCKED
                and entry.get("tool") == tool
                and entry.get("call_id") == call_id
                and entry.get("args_raw") == args_raw
            ),
            None,
        )
        if blocked_entry is None:
            approval["status"] = APPROVAL_FAILED
            return {
                "approval": approval,
                "errors": _restated(state, "errors")
                + ["人工批准的执行目标已不存在或不匹配，未执行"],
            }

        spec = resolve(tool)
        if spec is None or spec.risk != "high":
            approval["status"] = APPROVAL_FAILED
            return {
                "approval": approval,
                "errors": _restated(state, "errors")
                + ["人工批准的工具已不再可执行，未执行"],
            }

        tool_calls = _restated(state, "tool_calls") + [tool]
        result_entry, observation, error = await _execute_tool_call(
            spec=spec,
            call_id=call_id,
            args_raw=args_raw,
            round_no=blocked_entry.get("round", 0),
            session_factory=session_factory,
            retriever_provider=retriever_provider,
            user_id=state.get("user_id"),
            history=_history_window(state),
            rewriter=rewriter,
            trace=trace,
            node="execute_approved",
        )
        observations = _restated(state, "observations") + [
            "人工确认已通过，执行下列调用。",
            observation,
        ]
        errors = _restated(state, "errors")
        if error is not None:
            errors = errors + [error]
        approval["status"] = (
            APPROVAL_EXECUTED
            if result_entry.get("status") == EXECUTED
            else APPROVAL_FAILED
        )
        return {
            "approval": approval,
            "tool_calls": tool_calls,
            "tool_inputs": _restated(state, "tool_inputs") + [result_entry],
            "observations": observations,
            "errors": errors,
        }

    return execute_approved_node


def make_analysis_node(
    llm: Any, model: str, *, trace: TraceStore | None = None
) -> NodeFn:
    async def analysis_node(state: AgentState) -> dict[str, Any]:
        # 记忆的消费点 2：喂给模型的是"本轮切片 + 最近历史 + 自动召回快照"——旧
        # observations/errors 是全量审计，不属于本轮认知（读全量会把上一轮的结果与
        # 失败混进这轮的回答）。long_term_memory 由 turn_start 每轮刷新，值保持用户原话。
        facts: dict[str, Any] = {
            "user_input": state["user_input"],
            "intent": state.get("intent"),
            "risk_level": state.get("risk_level"),
            "long_term_memory": state.get("long_term_memory", []),
            "observations": this_turn(state, "observations"),
            "errors": this_turn(state, "errors"),
        }
        window = _history_window(state)
        if window:
            facts["history"] = window
        try:
            meta = await chat_meta(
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
        _emit(
            trace,
            TraceEvent(
                type="llm_call",
                node="analysis",
                latency_ms=meta.latency_ms,
                prompt_tokens=meta.prompt_tokens,
                completion_tokens=meta.completion_tokens,
                finish_reason=meta.finish_reason,
                payload={
                    "purpose": "analysis",
                    "model": model,
                    "content_chars": len(meta.content),
                },
            ),
        )
        answer = meta.content
        if not answer.strip():
            return {
                "final_answer": "模型未返回内容，未能给出结论。",
                "errors": _restated(state, "errors") + ["结果分析：模型返回空内容"],
            }
        return {"final_answer": answer}

    return analysis_node


def make_turn_end_node() -> NodeFn:
    """每轮出口：把本轮问答入册 history——reducer 字段，只返回增量 [entry]。

    返回全量会被 reducer 再并一次，记录静默变两倍（Day 9 实测）；"恰好 2 条"
    由集成测试钉住。

    history_status 判定读"本轮 errors 切片"而非全量：读全量会把上一轮的失败刻进
    后面每一轮（docs/memory-design.md §2.1 的单列纪律）。"failed" 含恢复过的
    失败轮（如参数被拒后重试成功）——Day 7 D-1 的思路：失败信息该被下一轮看见。

    不用 analysis 写 history：它有三个返回点，三处写同一件事是静默隐患。
    这里一处写入、无条件追加：analysis 三条路径都写 final_answer 且都不抛，
    所以 analysis 失败也必入册（带 history_status="failed"）。
    """

    async def turn_end_node(state: AgentState) -> dict[str, Any]:
        entry = {
            "user_input": state["user_input"],
            "final_answer": state.get("final_answer"),
            "history_status": HISTORY_FAILED if this_turn(state, "errors") else HISTORY_OK,
        }
        return {"history": [entry]}

    return turn_end_node


def route_after_intent(state: AgentState) -> str:
    return "planner" if state.get("intent") else "analysis"


def route_after_planner(state: AgentState) -> str:
    return "risk_check" if state.get("plan") else "analysis"


def route_after_risk_check(state: AgentState) -> str:
    return "confirm_gate" if state.get("risk_level") == "high" else "executor"


def route_after_risk_check_hitl(state: AgentState) -> str:
    """HITL 图专用分流：device_control 先生成提议，threshold_change 仍走旧闸门。

    非 HITL 图继续用 `route_after_risk_check`，所以“高风险意图不进 executor”的
    结构不变量只对非 HITL 图保持不变；HITL 图用单独的提案节点，不碰 executor。
    """
    if state.get("risk_level") != "high":
        return "executor"
    if state.get("intent") == "device_control":
        return "propose_control"
    return "confirm_gate"


def route_after_confirm_gate(state: AgentState) -> str:
    approval = state.get("approval") or {}
    return "execute_approved" if approval.get("status") == APPROVAL_APPROVED else "analysis"


def route_after_executor(state: AgentState) -> str:
    """回环的唯一出口控制器。四条规则按优先级：

    1. executor 发现未知/高风险工具 → confirm_gate（拦停，绝不继续执行）
    2. 本轮真的动了工具（执行/被拒/失败，只看本回合切片）→ 回 executor，把结果喂回模型再决定
    3. 但受两个上限约束：MAX_TOOL_ROUNDS 硬轮数，以及"连续两轮没成功执行"即停
    4. 其余（模型没再要工具、或撞上上限）→ analysis
    """
    if state.get("risk_level") == "high":
        return "confirm_gate"
    round_no = state.get("tool_round", 0)
    entries = this_turn(state, "tool_inputs")
    if not _acted_in_round(entries, round_no):
        return "analysis"
    if round_no >= MAX_TOOL_ROUNDS or _stalled_at(entries, round_no):
        return "analysis"
    return "executor"
