"""
一键演示 SmartOps-Agent 的核心能力。

当前版本（Day 22）：只演示 Query Rewrite 一步；其余 7 步在 Day 21 补全。

前置：
- PostgreSQL 已启动（docker-compose up -d）
- 环境变量 ZHIPUAI_API_KEY 已设置
- 服务已启动（python scripts/run_server.py）

用法：
    python scripts/demo.py
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

HEALTH_URL = "http://127.0.0.1:8000/health"

HISTORY = [
    {"user_input": "3 号机的温度是多少？", "final_answer": "109.68°C", "history_status": "ok"}
]
RAW_QUERY = "比正常范围高多少？"
EXPECTED_SECTION = "运行参数规格"


def check_prerequisites() -> None:
    """失败时给可操作的错误，不往下跑成一半。"""
    if not os.getenv("ZHIPUAI_API_KEY"):
        print("❌ 环境变量 ZHIPUAI_API_KEY 未设置")
        print("   请设置：export ZHIPUAI_API_KEY=your_key")
        sys.exit(1)

    import httpx

    try:
        response = httpx.get(HEALTH_URL, timeout=3)
    except httpx.HTTPError:
        print("❌ 服务未启动或端口不是 8000")
        print("   请运行：python scripts/run_server.py")
        sys.exit(1)
    if response.status_code != 200:
        print(f"❌ 服务 /health 返回 {response.status_code}")
        print("   请运行：python scripts/run_server.py")
        sys.exit(1)


async def demo_query_rewrite() -> None:
    """演示 Query Rewrite：raw vs rewritten 的检索命中对比（直接调改写器，不发 HTTP）。"""
    print("\n✅ 第 1 步（Day 22 骨架）：Query Rewrite")
    print("─" * 60)

    from app.api.deps import get_query_rewriter, get_retriever

    rewriter = get_query_rewriter()
    retriever = await get_retriever()
    filters = {"device_type": "compressor"}

    print(f"   对话历史：用户「{HISTORY[0]['user_input']}」→ 助手「{HISTORY[0]['final_answer']}」")
    print(f"   原始 query：{RAW_QUERY}")

    rewrite = await rewriter.rewrite(RAW_QUERY, HISTORY)
    print(f"   改写后：    {rewrite.rewritten}")
    print(f"   跳过判定：  {rewrite.skipped}（reason: {rewrite.reason}）")

    raw_chunks = await retriever.search(RAW_QUERY, top_k=5, filters=filters)
    new_chunks = await retriever.search(rewrite.rewritten, top_k=5, filters=filters)

    def hit(chunks) -> bool:
        return any(EXPECTED_SECTION in chunk.section for chunk in chunks)

    raw_hit = hit(raw_chunks)
    new_hit = hit(new_chunks)
    print(f"   raw 检索命中：       {raw_hit}")
    print(f"   rewritten 检索命中： {new_hit}")

    if not raw_hit and new_hit:
        print("   ✅ 改写有效：raw 未命中 → rewritten 命中")
    else:
        print("   ⚠️  改写效果中性或无效（检查语料是否变化）")

    print("\n   其余 7 步（健康问答 / 知识检索引用 / 工单 / 记忆 / HITL / SSE / 可观测性）")
    print("   将在 Day 21 补全。")


def main() -> int:
    check_prerequisites()
    asyncio.run(demo_query_rewrite())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
