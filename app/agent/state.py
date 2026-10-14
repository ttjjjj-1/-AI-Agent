"""Agent 状态契约：后续所有节点共享的唯一数据结构。

本模块只依赖标准库 typing，不引入任何框架类型：Phase 3 接 LangGraph 时是把
AgentState 直接作为图的 state schema 使用，而不是在这里加依赖。
"""

from typing import TypedDict


class AgentState(TypedDict):
    """一次 Agent 运行的完整状态。Day 4 只定义契约，不定义流转规则。

    user_input: 用户原始诉求，节点不得改写
    intent: 意图识别结果，未识别时为 None
    device_id: 从 user_input 解析出的目标设备，未解析出时为 None
    plan: Planner 产出的步骤，按执行顺序追加
    tool_calls: 已调用工具名，按调用顺序追加（审计与重复调用去重）
    observations: 工具返回的文本摘要，按调用顺序追加
    risk_level: Risk Check 的判定结果，"low" / "high"，未判定时为 None
    errors: 本轮发生过的失败说明（意图不识别、参数缺失、Tool 失败等）
    final_answer: 结果分析汇总出的回复，未生成时为 None
    """

    user_input: str
    intent: str | None
    device_id: int | None
    plan: list[str]
    tool_calls: list[str]
    observations: list[str]
    risk_level: str | None
    errors: list[str]
    final_answer: str | None


def new_agent_state(user_input: str) -> AgentState:
    """构造初始状态。

    三个 list 每次都必须新建：状态里的列表是可变的，若在模块级共享同一个对象，
    同进程内的多次运行会互相写入对方的 observations。
    """
    return AgentState(
        user_input=user_input,
        intent=None,
        device_id=None,
        plan=[],
        tool_calls=[],
        observations=[],
        risk_level=None,
        errors=[],
        final_answer=None,
    )
