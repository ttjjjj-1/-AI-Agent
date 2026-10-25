"""Day 10 Step 3：意图提示词的跨轮覆盖守卫（先红后改的红）。

为什么是内容守卫而不是行为测试：提示词的效果只能靠真机测——Step 2 的教训是
桩只证明"送到了"，不证明"模型会用"。这里锁的是**交付物的属性**：
新提示词必须说明多轮输入形态（history）与四种情形（指代/延续/对比/反例），
且原有的分类契约（六个 intent / 编号不当 ID / JSON-only 输出）不能被改写丢。

锚点句都是提示词里有意保留的句子：改文案时动了它们，这里必须一起红——
提醒"改的是契约，不是普通散文"。
"""

from app.agent.prompts import INTENT_SYSTEM_PROMPT


def test_intent_prompt_explains_history_input_form():
    """多轮输入形态必须写清：JSON 里 history 是什么、user_input 是本轮问题。

    没有这一段，模型收到 {"history": ..., "user_input": ...} 就是"未测变量"——
    Step 2 实测的失败形态（intent=unknown / device_id=null）。
    """
    prompt = INTENT_SYSTEM_PROMPT
    assert "history" in prompt, "必须说明多轮输入里的 history 字段"
    assert "user_input" in prompt, "必须说明 user_input 是本轮要识别的问题"


def test_intent_prompt_enumerates_four_cross_turn_shapes():
    """四种情形逐一点名（他裁定的"枚举完整面"）：指代 / 延续 / 对比 / 反例。

    反例（自带对象时不混入上一轮对象）必须写进提示词，否则 T4 可能从
    "没触发过度引用"变成"主动触发"。逐个点名而不是笼统说"结合历史"，
    是为了让每类情形都有可核对的句子。
    """
    prompt = INTENT_SYSTEM_PROMPT
    for shape in ("指代", "延续", "对比", "反例"):
        assert shape in prompt, f"跨轮四情形必须逐一点名：缺「{shape}」"


def test_intent_prompt_keeps_anti_carryover_and_original_contract():
    """反例句 + 原契约保真：改提示词不许把 Day 5 起就锁定的分类规则改写丢。"""
    prompt = INTENT_SYSTEM_PROMPT
    assert "绝不把 history 里问过的设备混进来" in prompt, "反例句必须存在（自带对象时不混入）"
    for intent_name in (
        "device_health_summary",
        "knowledge_query",
        "work_order_query",
        "device_control",
        "threshold_change",
        "unknown",
    ):
        assert intent_name in prompt, f"分类契约丢失：{intent_name}"
    assert "A-007" in prompt, "编号不当 ID 的规则（device_id 返回 null）必须保留"
    assert "只输出一个 JSON 对象" in prompt, "输出契约（JSON-only）必须保留"
