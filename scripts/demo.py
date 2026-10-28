"""
一键演示 SmartOps-Agent 的核心能力。

当前版本（Day 22）：只演示 Query Rewrite 一步；其余 7 步在 Day 21 补全。

前置：
- PostgreSQL 已启动（docker-compose up -d）
- 环境变量 ZHIPUAI_API_KEY 已设置
- 服务已启动（python scripts/run_server.py）

用法：
    python scripts/demo.py

说明：Query Rewrite 这一步直接复用 app/rag 的改写器与检索器（不经过 HTTP），
所以服务没起也能单独演示；后续依赖 HTTP 端点的 7 步在 Day 21 接入时再校验服务可达。
本步会真实调用模型 1 次 + embedding 若干次，请按预算授权运行。
"""

import asyncio
import sys
from pathlib import Path
from typing import Awaitable, Callable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HISTORY = [
    {
        "user_input": "3 号机的温度是多少？",
        "final_answer": "3号机的最新温度是109.68。",
        "history_status": "ok",
    }
]
QUESTION = "比正常范围高多少？"
EXPECTED_FILE = "A系列压缩机维修手册.md"
EXPECTED_SECTION = "运行参数规格"


async def step_query_rewrite() -> None:
    """指代消解：把「比正常范围高多少？」改写成自包含查询，再对比检索命中。"""
    from app.api.deps import get_query_rewriter, get_retriever

    rewriter = get_query_rewriter()
    retriever = await get_retriever()
    filters = {"device_type": "compressor"}

    print(f"  对话历史：用户「{HISTORY[0]['user_input']}」→ 助手「{HISTORY[0]['final_answer']}」")
    print(f"  当前问题：{QUESTION}")

    rewrite = await rewriter.rewrite(QUESTION, HISTORY)
    print(f"  改写结果：{rewrite.rewritten}")
    print(f"  skipped={rewrite.skipped}  reason={rewrite.reason}")

    raw_chunks = await retriever.search(QUESTION, top_k=5, filters=filters)
    new_chunks = await retriever.search(rewrite.rewritten, top_k=5, filters=filters)

    def hit_rank(chunks) -> str:
        for rank, chunk in enumerate(chunks, start=1):
            if chunk.source_file == EXPECTED_FILE and EXPECTED_SECTION in chunk.section:
                return f"命中（第 {rank} 位）"
        return "未命中"

    print(f"  目标块：{EXPECTED_FILE} §{EXPECTED_SECTION}")
    print(f"  原 query 检索：{hit_rank(raw_chunks)}")
    print(f"  改写后检索：{hit_rank(new_chunks)}")


# (步骤名, 说明, 函数)；函数为 None 的是 Day 21 补全的占位步骤。
STEPS: list[tuple[str, str, Callable[[], Awaitable[None]] | None]] = [
    ("query_rewrite", "Query Rewrite：指代消解 → 检索命中", step_query_rewrite),
    ("device_query", "设备实时状态查询", None),
    ("work_order", "设备工单查询", None),
    ("rag_citation", "知识库检索与引用", None),
    ("memory", "跨会话长期记忆", None),
    ("hitl", "高风险操作人工确认", None),
    ("sse_stream", "节点流 SSE 事件", None),
    ("observability", "AgentRun / AgentEvent 可观测性", None),
]


def main() -> int:
    completed = 0
    for index, (name, title, step) in enumerate(STEPS, start=1):
        print(f"\n[{index}/8] {name} —— {title}")
        if step is None:
            print("  （Day 21 补全）")
            continue
        asyncio.run(step())
        completed += 1
    print(f"\n本次完成 {completed} 步；其余步骤待 Day 21 补全。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
