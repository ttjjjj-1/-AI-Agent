"""Agent 节点：读 state → 决定做什么 → 调 Tool/LLM → 写回 state。

本模块**不写业务规则**（统计口径、状态语义全在 Service），也**不 import
app.core.database / openai**：LLM 客户端、会话工厂、模型名一律由 build_agent_graph
注入。SDK 的响应字段形状只在 app/core/llm.py 里出现，这里只看见 ToolCallResult。
"""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from pydantic import ValidationError

from app.agent.prompts import (
    ANALYSIS_SYSTEM_PROMPT,
    INTENT_SYSTEM_PROMPT,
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
from app.core.llm import ToolTurn, chat, chat_with_tools
from app.tools.registry import TOOL_SCHEMAS, ToolSpec, resolve

# `knowledge_query` 必须进只读集合，只加进 KNOWN_INTENTS 没有用：planner 对不在
# READ_ONLY_INTENTS / HIGH_RISK_INTENTS 里的意图一律走 `{"plan": []}` 那条出口
# （"没有可执行的意图"），executor 根本不会被调用——那等于加了一个"能被识别、但识别完
# 就死"的枚举值（docs/rag-design.md §14.2）。
READ_ONLY_INTENTS = frozenset({"device_health_summary", "knowledge_query"})
HIGH_RISK_INTENTS = frozenset({"device_control", "threshold_change"})
KNOWN_INTENTS = READ_ONLY_INTENTS | HIGH_RISK_INTENTS | {"unknown"}

# Day 6 起 plan 的语义是"执行许可标记"，不再是步骤清单：executor 改由模型决定
# 调哪个工具，planner 只回答"这一轮允不允许尝试工具"。
TOOL_PERMISSION = "tool_attempt"

NodeFn = Callable[[AgentState], Awaitable[dict[str, Any]]]

# tool_inputs 每条记录的 status，route_after_executor 靠它判断要不要再来一轮
EXECUTED = "executed"
REJECTED = "rejected_args"
FAILED = "failed"
BLOCKED = "blocked"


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


def make_turn_start_node() -> NodeFn:
    """每轮入口：把 5 个"改变这一轮行为"的字段无条件归零，并重算回合边界。

    为什么是独立节点而不是调用方自己重置（Day 9 Step 2 选案 B）：重置规则收进图内
    才能单点维护、被测试钉住（拓扑测试 + 返回键守卫见 tests/）；为什么不是并进
    intent：intent 有三个返回点，重置合并进去后"哪些键归谁"会变成静默约定。

    只重置 intent / device_id / plan / risk_level / tool_round。四个累积 list
    （tool_calls / tool_inputs / observations / errors）刻意不重置——截取由
    turn_boundaries 完成：三个列表在入口处的长度就是本轮的切片起点，之后
    所有"本轮"判定与回喂都走 this_turn（缺口 1 轮号撞车、缺口 2 意外喂历史
    的共同修法，见 docs/memory-design.md §4）。注意这两个键不同性质：
    前五个是"归零"，turn_boundaries 是"重算"——但它读旧值只为量长度，不写回。
    """

    async def turn_start_node(state: AgentState) -> dict[str, Any]:
        return {
            "intent": None,
            "device_id": None,
            "plan": [],
            "risk_level": None,
            "tool_round": 0,
            "turn_boundaries": {key: len(state.get(key, [])) for key in TURN_BOUNDARY_KEYS},
        }

    return turn_start_node


def make_intent_node(llm: Any, model: str) -> NodeFn:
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
            raw = await chat(llm, system=INTENT_SYSTEM_PROMPT, user=user_prompt, model=model)
            parsed = _parse_json_object(raw)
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


def make_confirm_gate_node() -> NodeFn:
    """高风险闸门：不调用任何 Tool、不写任何数据，只留一条拦停说明。

    Phase 8 会把这个节点换成 LangGraph interrupt() + checkpointer，实现"暂停等人确认
    后继续"。现在它只能拦停并说明，不能恢复执行——这两件事不要混为一谈。
    """

    async def confirm_gate_node(state: AgentState) -> dict[str, Any]:
        blocked = [
            entry.get("tool")
            for entry in this_turn(state, "tool_inputs")
            if entry.get("status") == BLOCKED
        ]
        subject = ", ".join(str(name) for name in blocked if name) or ", ".join(
            state.get("plan") or []
        ) or str(state.get("intent"))
        note = (
            f"高风险或未授权的操作（{subject}）已被风险检查拦下：需要人工确认后才能执行，"
            "本轮未调用任何工具。"
        )
        return {"observations": _restated(state, "observations") + [note]}

    return confirm_gate_node


def _task_brief(state: AgentState) -> str:
    return json.dumps(
        {
            "user_input": state["user_input"],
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


def make_executor_node(
    llm: Any,
    model: str,
    session_factory: Callable[[], Any],
    retriever_provider: Callable[[], Awaitable[Any]] | None = None,
) -> NodeFn:
    """执行器：模型决定调哪个工具，这里负责授权判定、参数校验、执行与留痕。

    顺序不能换：先 resolve（注册表=唯一授权来源）→ 再 risk → 再解析参数 → 再
    model_validate → 最后才按 `spec.deps` 注入依赖并真调用。任何一步不过就记 error 并
    跳过，绝不"顺手执行"。

    `retriever_provider` 是**惰性**的检索装配入口：只有当某个工具的 `deps` 声明了
    `retriever` 时才 await 它。建一次索引要编码整份语料，为一轮用不到检索的普通问答
    预付这笔成本既慢又花钱。给默认值 `None` 而不必填：`build_agent_graph` 有 46 个测试
    调用点，必填等于全改一遍；代价由一条 AST 守卫 + 一条 FAILED 测试兜住（§14.8 R3）。
    """

    async def _injected_for(spec: ToolSpec) -> dict[str, Any]:
        """按注册表的声明注入执行期依赖；没声明的不注，未知名字当场报错。

        未知依赖名 raise 而不是忽略，和 `app/rag/retriever.py` 拒绝未知过滤键是同一条
        理由：忽略的失败形状是"结果看起来正常"，属于最难归因的那一类。
        """
        out: dict[str, Any] = {}
        for name in spec.deps:
            if name == "session_factory":
                out["session_factory"] = session_factory
            elif name == "retriever":
                if retriever_provider is None:
                    raise RetrieverNotConfigured(
                        "组合根未装配 retriever_provider"
                    )
                out["retriever"] = await retriever_provider()
            else:
                raise RuntimeError(f"工具 {spec.name} 声明了未知依赖 {name!r}")
        return out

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

        acted = False
        for call in result.tool_calls:
            acted = True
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
                continue
            if spec.risk == "high":
                entry.update(status=BLOCKED, result="高风险工具，未经人工确认不得执行")
                tool_inputs = tool_inputs + [entry]
                errors = errors + [f"工具 {call.name} 属高风险，已拒绝执行"]
                risk_level = "high"
                continue

            tool_calls = tool_calls + [call.name]
            try:
                params = spec.params_model.model_validate(json.loads(call.arguments))
            except Exception as exc:
                entry.update(status=REJECTED, result=f"参数不合法：{_failure_detail(exc)}")
                tool_inputs = tool_inputs + [entry]
                observations = observations + [f"{call.name} 参数被拒绝，未执行"]
                errors = errors + [f"{call.name} 参数不合法：{type(exc).__name__}"]
                continue

            try:
                injected = await _injected_for(spec)
                payload = await spec.fn(**params.model_dump(), **injected)
            except Exception as exc:
                entry.update(status=FAILED, result=f"执行失败：{_failure_detail(exc)}")
                tool_inputs = tool_inputs + [entry]
                observations = observations + [f"{call.name} 执行失败"]
                errors = errors + [f"{call.name} 失败：{type(exc).__name__}"]
                continue

            rendered = json.dumps(payload, ensure_ascii=False)
            entry.update(status=EXECUTED, result=rendered)
            tool_inputs = tool_inputs + [entry]
            observations = observations + [f"{call.name} 结果：{rendered}"]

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


def make_analysis_node(llm: Any, model: str) -> NodeFn:
    async def analysis_node(state: AgentState) -> dict[str, Any]:
        # 记忆的消费点 2：喂给模型的是"本轮切片 + 最近历史"——旧 observations/errors
        # 是全量审计，不属于本轮认知（读全量会把上一轮的结果与失败混进这轮的回答）。
        facts: dict[str, Any] = {
            "user_input": state["user_input"],
            "intent": state.get("intent"),
            "risk_level": state.get("risk_level"),
            "observations": this_turn(state, "observations"),
            "errors": this_turn(state, "errors"),
        }
        window = _history_window(state)
        if window:
            facts["history"] = window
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
