"""Agent 状态契约：后续所有节点共享的唯一数据结构。

本模块只依赖标准库 typing，不引入任何框架类型：Phase 3 接 LangGraph 时是把
AgentState 直接作为图的 state schema 使用，而不是在这里加依赖。
"""

from typing import TypedDict

# 工具回环的硬上限。LangGraph 1.2.15 的 DEFAULT_RECURSION_LIMIT 实测是 10007，
# 拿它当兜底等于没有兜底（一次越界要烧上万次模型调用），所以轮数必须由这里显式限制。
MAX_TOOL_ROUNDS = 4


class AgentState(TypedDict):
    """一次 Agent 运行的完整状态。只定义契约，不定义流转规则。

    user_input: 用户原始诉求，节点不得改写
    intent: 意图识别结果，未识别时为 None
    device_id: 从 user_input 解析出的目标设备数字 ID，未解析出时为 None
    plan: Planner 给出的**执行许可**（Day 6 起语义收窄）。executor 不再按它逐步执行，
        只由它决定"本轮允不允许尝试工具"：空 = 不执行，非空 = 放行到 Risk Check
    tool_calls: 已发起的工具调用名，按顺序追加（含失败的调用，用于审计）
    tool_inputs: 与 tool_calls 同序的参数快照 {"tool", "args"}；args 是**校验前**的
        原始值，这样模型给了非法参数时审计里仍留有它到底给了什么
    observations: 工具返回的文本摘要，按调用顺序追加
    tool_round: 已进入 executor 的次数，用于强制执行 MAX_TOOL_ROUNDS
    risk_level: Risk Check 的判定结果，"low" / "high"，未判定时为 None
    errors: 本轮发生过的失败说明（意图不识别、参数缺失、未知工具、Tool 失败等）
    final_answer: 结果分析汇总出的回复，未生成时为 None
    """

    user_input: str
    intent: str | None
    device_id: int | None
    plan: list[str]
    tool_calls: list[str]
    tool_inputs: list[dict]
    observations: list[str]
    tool_round: int
    risk_level: str | None
    errors: list[str]
    final_answer: str | None


def new_agent_state(user_input: str) -> AgentState:
    """构造初始状态。

    四个 list 每次都必须新建：状态里的列表是可变的，若在模块级共享同一个对象，
    同进程内的多次运行会互相写入对方的 observations。
    """
    return AgentState(
        user_input=user_input,
        intent=None,
        device_id=None,
        plan=[],
        tool_calls=[],
        tool_inputs=[],
        observations=[],
        tool_round=0,
        risk_level=None,
        errors=[],
        final_answer=None,
    )
