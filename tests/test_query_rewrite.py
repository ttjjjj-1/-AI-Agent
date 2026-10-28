"""Day 22：Query Rewrite（RAG 流水线第一段）的红测试——全桩，零真机。

改写器只依赖注入的 `complete(system, user)` 可等待函数，不 import app.core，
所以这里连 LLM 客户端形状都不用摆。规则跳过判定与 fail-open 是本文件的主断言对象。
"""

from typing import Any

import pytest

from app.rag.rewrite import QueryRewrite, QueryRewriter

HISTORY = [
    {
        "user_input": "3 号机的温度是多少？",
        "final_answer": "3号机的最新温度是109.68。",
        "history_status": "ok",
    }
]


class StubCompleter:
    """按脚本返回；记下每次收到的 system/user，异常直接抛出制造失败。"""

    def __init__(self, *replies: str | Exception) -> None:
        self._replies = list(replies)
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


async def test_pronoun_query_is_rewritten_with_explicit_device():
    completer = StubCompleter("3 号机（压缩机）排气温度比正常范围高多少")
    rewriter = QueryRewriter(completer)

    rewrite = await rewriter.rewrite("比正常范围高多少？", HISTORY)

    assert rewrite == QueryRewrite(
        original="比正常范围高多少？",
        rewritten="3 号机（压缩机）排气温度比正常范围高多少",
        skipped=False,
        reason=None,
    )
    assert len(completer.calls) == 1
    _system, user = completer.calls[0]
    assert "109.68" in user, "改写提示词必须带上最近轮的历史，否则指代无从解析"
    assert "比正常范围高多少？" in user


async def test_explicit_device_id_skips_without_calling_llm():
    completer = StubCompleter()
    rewriter = QueryRewriter(completer)

    rewrite = await rewriter.rewrite("3 号机怎么样", HISTORY)

    assert rewrite.skipped is True
    assert rewrite.reason == "explicit_device_id"
    assert rewrite.rewritten == "3 号机怎么样"
    assert completer.calls == [], "规则命中时必须一次 LLM 都不调"


@pytest.mark.parametrize(
    ("query", "reason"),
    [
        ("A-007 现在怎么样", "explicit_device_id"),
        ("压缩机的额定排气温度范围", "explicit_device_type"),
    ],
)
async def test_device_code_and_type_word_also_skip(query: str, reason: str):
    completer = StubCompleter()
    rewrite = await QueryRewriter(completer).rewrite(query, HISTORY)

    assert rewrite.skipped is True
    assert rewrite.reason == reason
    assert completer.calls == []


async def test_no_history_skips_without_calling_llm():
    completer = StubCompleter()
    rewrite = await QueryRewriter(completer).rewrite("比正常范围高多少？", [])

    assert rewrite.skipped is True
    assert rewrite.reason == "no_history"
    assert rewrite.rewritten == "比正常范围高多少？"
    assert completer.calls == []


async def test_llm_failure_fails_open_with_original_query():
    completer = StubCompleter(RuntimeError("endpoint down"))
    rewrite = await QueryRewriter(completer).rewrite("比正常范围高多少？", HISTORY)

    assert rewrite.skipped is False, "调用发生过，只是没得到可用输出"
    assert rewrite.reason == "llm_failed"
    assert rewrite.rewritten == "比正常范围高多少？"


async def test_blank_reply_also_fails_open():
    completer = StubCompleter("   \n ")
    rewrite = await QueryRewriter(completer).rewrite("比正常范围高多少？", HISTORY)

    assert rewrite.reason == "llm_failed"
    assert rewrite.rewritten == "比正常范围高多少？"


async def test_rewritten_query_is_capped_at_200_chars_and_stripped():
    completer = StubCompleter("  " + "长" * 500 + "  ")
    rewrite = await QueryRewriter(completer).rewrite("比正常范围高多少？", HISTORY)

    assert len(rewrite.rewritten) == 200
    assert rewrite.rewritten == "长" * 200


async def test_prompt_only_receives_the_last_two_turns():
    old = {
        "user_input": "很久以前的问题",
        "final_answer": "很久以前的答案",
        "history_status": "ok",
    }
    newer = HISTORY[0]
    latest = {
        "user_input": "那它的压力呢？",
        "final_answer": "最新压力 2.47。",
        "history_status": "ok",
    }
    completer = StubCompleter("3 号机（压缩机）排气温度比正常范围高多少")
    await QueryRewriter(completer).rewrite("比正常范围高多少？", [old, newer, latest])

    _system, user = completer.calls[0]
    assert "很久以前" not in user, "提示词只喂最近 1–2 轮，不是全量 history"
    assert "2.47" in user
