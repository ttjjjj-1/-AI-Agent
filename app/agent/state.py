"""Agent 状态契约：后续所有节点共享的唯一数据结构。

本模块只依赖标准库（typing + operator），不引入任何框架类型：Phase 3 接 LangGraph 时
是把 AgentState 直接作为图的 state schema 使用，而不是在这里加依赖。
"""

from operator import add
from typing import Annotated, Any, TypedDict

# 工具回环的硬上限。LangGraph 1.2.15 的 DEFAULT_RECURSION_LIMIT 实测是 10007，
# 拿它当兜底等于没有兜底（一次越界要烧上万次模型调用），所以轮数必须由这里显式限制。
MAX_TOOL_ROUNDS = 4

# executor 每条 tool_inputs 记录必须包含的键。缺任一个即视为契约破坏：
# 重建历史时不再"缺哪个补默认值"，而是直接炸——静默的空壳会一路发给模型。
TOOL_INPUT_KEYS = ("round", "call_id", "tool", "args_raw", "status", "result")

# history 条目必须包含的键。同 TOOL_INPUT_KEYS 的理由：把契约钉在常量上，
# 守卫测试与写入方各引一处，改键名时两边一起红。
# "history_status" 刻意不叫 "status"：HTTP 响应还有一枚 answer_status，同名会
# 让两个判据长得一样（Day 11 Q6 裁定 B，见 docs/http-endpoint-design.md）。
HISTORY_ENTRY_KEYS = ("user_input", "final_answer", "history_status")

# turn_boundaries 必须恰好包含的键：三个"按回合切片"的累积列表名。
TURN_BOUNDARY_KEYS = ("tool_inputs", "observations", "errors")


class ToolInputMalformedError(RuntimeError):
    """`tool_inputs` 条目不符合契约（缺键）。

    这是编程错误，不是业务错误，所以刻意不放进 app/core/exceptions.py——那个文件是
    "Service 抛出、API 处理器翻译成 HTTP"的领域异常之家，而契约破坏不该被翻译成 404。
    让整轮 run 失败，也比给模型发一条 arguments 为空的历史记录要好。
    """


class AgentState(TypedDict):
    """一次 Agent 运行的完整状态。只定义契约，不定义流转规则。

    user_input: 用户原始诉求，节点不得改写
    user_id: 会话级用户标识（Day 14）：客户端自报，None = 匿名。turn_start 不重置；
        None 时记忆 Tool no-op，不建 anonymous 共享桶。未鉴权（G-13）
    long_term_memory: 会话级长期记忆快照（Day 14 方案 C）：每轮由 turn_start 从
        user_memory 自动读取该用户全部记忆，元素为 {"key","value","updated_at"}；
        value 是用户原话字符串。它不是审计字段，不参与风险判定；匿名时为空列表
    intent: 意图识别结果，未识别时为 None
    device_id: 从 user_input 解析出的目标设备数字 ID，未解析出时为 None
    plan: Planner 给出的**执行许可**（Day 6 起语义收窄）。executor 不再按它逐步执行，
        只由它决定"本轮允不允许尝试工具"：空 = 不执行，非空 = 放行到 Risk Check
    tool_calls: 已发起的工具调用名，按顺序追加。只记录**通过了授权判定**的调用，
        因此被 BLOCKED 的调用不在这里
    tool_inputs: 每次调用的完整审计与回喂记录，每条是一个 dict，键固定为
        {"round", "call_id", "tool", "args_raw", "status", "result"}（见 TOOL_INPUT_KEYS）。
        args_raw 是**校验前**的模型原始字符串；status 取 executed / rejected_args /
        failed / blocked；result 是回喂给模型的内容（成功时为工具返回的 JSON 文本）。
        注意：它与 tool_calls **不同序也不同长**——BLOCKED 分支只写 tool_inputs，
        不写 tool_calls。任何需要把两者关联起来的消费者必须按 call_id 配对，
        不能按下标对齐（call_id 关联本身的缺口见 D-2，尚未修）
    observations: 面向人与模型的文本流，按调用顺序追加
    tool_round: 已进入 executor 的次数，用于强制执行 MAX_TOOL_ROUNDS
    risk_level: Risk Check 的判定结果，"low" / "high"，未判定时为 None；
        executor 发现未注册或高风险工具时也会把它改写为 "high"
    approval: 本轮唯一一次人工确认的记录；None = 本轮没有确认动作。由
        confirm_gate 写入、execute_approved 更新、turn_start 每轮重置。
        **不是审计日志**：operator/comment 由客户端自报，未验证、不持久化；
        设计边界见 docs/hitl-design.md §10
    errors: 本轮发生过的失败说明（意图不识别、参数缺失、未知工具、Tool 失败等）
    final_answer: 结果分析汇总出的回复，未生成时为 None
    history: 跨轮记忆：turn_end 每轮追加一条 {"user_input", "final_answer", "history_status"}
        （键见 HISTORY_ENTRY_KEYS）。唯一带 reducer 的字段（操作符 add），写入方只返回
        增量 [entry]——返回全量会被 reducer 再并一次，记录静默变两倍（Day 9 实测）。
        history_status 为 "ok" / "failed"（failed = 本轮出现过失败记录，含恢复过的失败轮）
    turn_boundaries: 三个累积列表各自的"本轮记录起点"索引（键见 TURN_BOUNDARY_KEYS），
        由 turn_start 每轮重算。消费者一律经 this_turn 切片——判"本轮是否/曾出现 X"
        时读全量会把上一轮的事刻进本轮（缺口 1/2 的修法，见 docs/memory-design.md）
    """

    user_input: str
    user_id: str | None
    long_term_memory: list[dict]
    intent: str | None
    device_id: int | None
    plan: list[str]
    tool_calls: list[str]
    tool_inputs: list[dict]
    observations: list[str]
    tool_round: int
    risk_level: str | None
    approval: dict | None
    errors: list[str]
    final_answer: str | None
    history: Annotated[list[dict], add]
    turn_boundaries: dict[str, int]


def new_agent_state(user_input: str, *, user_id: str | None = None) -> AgentState:
    """构造初始状态。

    `user_id` 是会话级标识：由调用方在开新会话时传入，之后由 checkpoint 继承；
    turn_start 不重置它。None = 匿名，记忆 Tool 会 no-op。

    五个 list 每次都必须新建：状态里的列表是可变的，若在模块级共享同一个对象，
    同进程内的多次运行会互相写入对方的 observations。turn_boundaries 同理每次
    新建（全 0 = 空列表的起点）。
    """
    return AgentState(
        user_input=user_input,
        user_id=user_id,
        long_term_memory=[],
        intent=None,
        device_id=None,
        plan=[],
        tool_calls=[],
        tool_inputs=[],
        observations=[],
        tool_round=0,
        risk_level=None,
        approval=None,
        errors=[],
        final_answer=None,
        history=[],
        turn_boundaries={key: 0 for key in TURN_BOUNDARY_KEYS},
    )


def turn_start_index(state: AgentState, key: str) -> int:
    """本轮起点在 `key` 列表中的索引。

    缺边界时按 0 处理（整列表都属于本轮）——单轮运行与单元测试里的不完整 state
    都是这个语义；真实多轮里 turn_start 必先写边界，读取永远发生在它之后。
    """
    boundaries = state.get("turn_boundaries", {})
    return int(boundaries.get(key, 0))


def this_turn(state: AgentState, key: str) -> list[Any]:
    """`key` 列表里属于本轮的切片。

    喂提示词、判"本轮是否/曾出现 X"一律经这里（缺口 1/2 的收口点）：读全量会把
    上一轮的事刻进本轮——空转、旧工具记录回喂、失败误标，都是同一件事的三种症状。

    住在 state.py 而非 nodes.py：它就是 State 逻辑；且 HTTP 路由与 turn_end 是
    同一判定（本轮 errors 是否为空）的两个消费者，实现只许一份（Day 11 Q6）。
    """
    return list(state.get(key, []))[turn_start_index(state, key) :]  # type: ignore[arg-type]
