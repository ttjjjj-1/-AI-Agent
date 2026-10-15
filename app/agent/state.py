"""Agent 状态契约：后续所有节点共享的唯一数据结构。

本模块只依赖标准库 typing，不引入任何框架类型：Phase 3 接 LangGraph 时是把
AgentState 直接作为图的 state schema 使用，而不是在这里加依赖。
"""

from typing import TypedDict

# 工具回环的硬上限。LangGraph 1.2.15 的 DEFAULT_RECURSION_LIMIT 实测是 10007，
# 拿它当兜底等于没有兜底（一次越界要烧上万次模型调用），所以轮数必须由这里显式限制。
MAX_TOOL_ROUNDS = 4

# executor 每条 tool_inputs 记录必须包含的键。缺任一个即视为契约破坏：
# 重建历史时不再"缺哪个补默认值"，而是直接炸——静默的空壳会一路发给模型。
TOOL_INPUT_KEYS = ("round", "call_id", "tool", "args_raw", "status", "result")


class ToolInputMalformedError(RuntimeError):
    """`tool_inputs` 条目不符合契约（缺键）。

    这是编程错误，不是业务错误，所以刻意不放进 app/core/exceptions.py——那个文件是
    "Service 抛出、API 处理器翻译成 HTTP"的领域异常之家，而契约破坏不该被翻译成 404。
    让整轮 run 失败，也比给模型发一条 arguments 为空的历史记录要好。
    """


class AgentState(TypedDict):
    """一次 Agent 运行的完整状态。只定义契约，不定义流转规则。

    user_input: 用户原始诉求，节点不得改写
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
