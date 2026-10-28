"""Query Rewrite：把依赖上下文的问句改写成自包含的检索查询（RAG 流水线第一段）。

**为什么在 app/rag 而不在 Tool 里**：AGENTS.md §8 把 Query Rewrite 列为 RAG 的正式阶段；
§12.5 决定四要求 app/rag 不 import app.core——所以模型调用不在这里构造，而是由组合根
注入一个 `complete(system, user) -> Awaitable[str]` 可等待函数。本模块只 import 标准库。

**规则先判、LLM 后补**（Day 22 裁定）：query 自带显式设备标识（数字 / A-xxx 编号 /
五个机型词）或没有 history 时，规则直接跳过——这类问题补不出新信息，调模型纯属花钱
加延迟。只有既无标识、又有上下文时才问一次模型。

**fail-open**：改写是增强，不对检索行使否决权。模型失败/空输出/超长之外的一切异常
都退回原 query，并如实记 `llm_failed`。
"""

import re
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Sequence

# 与模型参数 `query` 的 max_length 同值（Day 22 裁定）：改写结果不得超过它。
QUERY_LIMIT = 200
# 提示词只喂最近 1–2 轮，不喂全量 history。
HISTORY_TURNS = 2
# 单条历史答案在提示词里的截断长度——改写只需要"说了哪台设备/哪个数"。
HISTORY_EXCERPT = 200

DEVICE_CODE_PATTERN = re.compile(r"A-\d{3}", re.IGNORECASE)
DEVICE_TYPE_WORDS = ("压缩机", "电机", "泵", "阀", "传感器", "compressor", "motor", "pump", "valve", "sensor")

REWRITE_SYSTEM_PROMPT = (
    "你是知识库检索的前置改写器。把用户当前问题改写成一条**自包含**的检索查询："
    "补全指代（如「那台机器」「它」「比正常范围高多少」）所指的设备、机型与参数，"
    "保留原问题的全部约束和数值。只输出改写后的查询本身，不要解释、不要引号、"
    f"不超过 {QUERY_LIMIT} 字符。当前问题已经自包含时，原样输出。"
)


@dataclass(frozen=True)
class QueryRewrite:
    original: str
    rewritten: str
    # True = 没调用模型（规则命中或未装配改写器）；False = 调用过（可能失败）。
    skipped: bool
    reason: str | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "original": self.original,
            "rewritten": self.rewritten,
            "skipped": self.skipped,
            "reason": self.reason,
        }


def _skip_reason(query: str) -> str | None:
    """显式设备标识的跳过判定。数字规则刻意宽：宁可少改写一次，不猜错指代。"""
    if any(char.isdigit() for char in query) or DEVICE_CODE_PATTERN.search(query):
        return "explicit_device_id"
    lowered = query.lower()
    if any(word in lowered for word in DEVICE_TYPE_WORDS):
        return "explicit_device_type"
    return None


def _recent_dialogue(history: Sequence[dict[str, Any]]) -> str:
    lines: list[str] = []
    for entry in history[-HISTORY_TURNS:]:
        question = str(entry.get("user_input") or "").strip()
        answer = str(entry.get("final_answer") or "").strip()
        if question:
            lines.append(f"用户：{question[:HISTORY_EXCERPT]}")
        if answer:
            lines.append(f"助手：{answer[:HISTORY_EXCERPT]}")
    return "\n".join(lines)


class QueryRewriter:
    """`complete` 由组合根注入（通常是 app.core.llm.chat 的偏函数），本类不碰 SDK 形状。"""

    def __init__(self, complete: Callable[[str, str], Awaitable[str]]) -> None:
        self._complete = complete

    async def rewrite(
        self, query: str, history: Sequence[dict[str, Any]] | None
    ) -> QueryRewrite:
        original = query[:QUERY_LIMIT]
        reason = _skip_reason(query)
        if reason is not None:
            return QueryRewrite(original, original, True, reason)

        dialogue = _recent_dialogue(history or [])
        if not dialogue:
            return QueryRewrite(original, original, True, "no_history")

        prompt = f"最近对话：\n{dialogue}\n\n当前问题：{query}"
        try:
            reply = await self._complete(REWRITE_SYSTEM_PROMPT, prompt)
        except Exception:
            return QueryRewrite(original, original, False, "llm_failed")

        rewritten = (reply or "").strip()[:QUERY_LIMIT]
        if not rewritten:
            return QueryRewrite(original, original, False, "llm_failed")
        return QueryRewrite(original, rewritten, False, None)
