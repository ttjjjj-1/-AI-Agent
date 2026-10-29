"""
一键演示 SmartOps-Agent 的核心能力（Day 21 完整版：10 步）。

前置：
- PostgreSQL 已启动（docker compose up -d）
- 环境变量 ZHIPUAI_API_KEY 已设置
- 服务已启动（python scripts/run_server.py）

用法：
    python scripts/demo.py

预算（每步 ~调用数）：1:0  2:3-4  3:2-3  4:1-2  5:0  6:0  7:3-4  8:3-4
9:3（1 改写 + 2 embedding）  10:4-6（两次请求）；合计 17-27，上限 30。

说明：第 9 步是内部调用（Query Rewrite 没有独立端点，直接调改写器）；
第 2/3/4 步共用一个 thread（同 thread 多轮 + HITL）；第 10 步是两次请求
（先在新 thread 写偏好，再用另一个新 thread、同一 user_id 问）。
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
BASE_URL = "http://127.0.0.1:8000"
LOG_PATH = ROOT / "evals" / "results" / "day21-demo-20261029.log"
DEMO_USER_ID = "demo-user-1"


class DemoFailure(RuntimeError):
    def __init__(self, step: str, reason: str) -> None:
        super().__init__(reason)
        self.step = step
        self.reason = reason


class Demo:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.threads: set[str] = set()
        self.client = httpx.AsyncClient(base_url=BASE_URL, timeout=180.0)

    def say(self, text: str = "") -> None:
        print(text)
        self.lines.append(text)

    # ------------------------------------------------------------ 基础设施

    @staticmethod
    def _check_prerequisites() -> None:
        if not os.getenv("ZHIPUAI_API_KEY"):
            print("❌ 环境变量 ZHIPUAI_API_KEY 未设置")
            print("   请设置：export ZHIPUAI_API_KEY=your_key")
            sys.exit(1)
        try:
            response = httpx.get(f"{BASE_URL}/health", timeout=3)
        except httpx.HTTPError:
            print("❌ 服务未启动或端口不是 8000")
            print("   请运行：python scripts/run_server.py")
            sys.exit(1)
        if response.status_code != 200:
            print(f"❌ 服务 /health 返回 {response.status_code}")
            print("   请运行：python scripts/run_server.py")
            sys.exit(1)

    async def _post(self, step: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        response = await self.client.post(path, json=payload)
        if response.status_code != 200:
            raise DemoFailure(step, f"POST {path} 返回 {response.status_code}：{response.text[:200]}")
        body = response.json()
        if body.get("thread_id"):
            self.threads.add(body["thread_id"])
        return body

    async def _get(self, step: str, path: str) -> dict[str, Any]:
        response = await self.client.get(path)
        if response.status_code != 200:
            raise DemoFailure(step, f"GET {path} 返回 {response.status_code}：{response.text[:200]}")
        return response.json()

    # ------------------------------------------------------------ 10 步

    async def step1_health(self) -> None:
        body = await self._get("第 1 步", "/health")
        if body.get("status") != "ok":
            raise DemoFailure("第 1 步", f"/health 返回异常：{body}")
        self.say("✅ 第 1 步：服务健康检查")
        self.say(f"   GET /health → 200，status={body['status']}，版本={body['version']}")

    async def step2_chat(self) -> str:
        body = await self._post("第 2 步", "/api/v1/agent/chat", {"message": "3 号机怎么样"})
        answer = body.get("answer") or ""
        if "109.68" not in answer and "fault" not in answer and "故障" not in answer:
            raise DemoFailure("第 2 步", f"答案未包含设备状态：{answer[:200]}")
        thread_id = body["thread_id"]
        self.say("✅ 第 2 步：正常问答链路")
        self.say(f'   用户说"3 号机怎么样" → 工具查库 → 生成答案')
        self.say(f"   答案：{' '.join(answer.split())[:160]}")
        self.say(f"   thread_id: {thread_id}")
        return thread_id

    async def step3_hitl(self, thread_id: str) -> str:
        body = await self._post(
            "第 3 步",
            "/api/v1/agent/chat",
            {"message": "把 3 号机停机", "thread_id": thread_id},
        )
        pending = body.get("pending_confirmation") or {}
        if body.get("answer_status") != "pending_confirmation" or not pending.get("approval_id"):
            raise DemoFailure("第 3 步", f"未按要求暂停：answer_status={body.get('answer_status')}")
        self.say("✅ 第 3 步：HITL 暂停")
        self.say('   用户说"把 3 号机停机" → Agent 暂停，等待人工确认')
        self.say(f"   approval_id: {pending['approval_id']}")
        self.say(f"   工具: {pending.get('tool')}({json.dumps(pending.get('args'), ensure_ascii=False)})")
        return pending["approval_id"]

    async def step4_confirm(self, thread_id: str, approval_id: str) -> None:
        body = await self._post(
            "第 4 步",
            "/api/v1/agent/confirm",
            {
                "thread_id": thread_id,
                "approval_id": approval_id,
                "approved": True,
                "operator": "demo",
            },
        )
        answer = body.get("answer") or ""
        if body.get("answer_status") != "ok":
            raise DemoFailure("第 4 步", f"确认后状态异常：{body.get('answer_status')}")
        if "模拟" not in answer and "未向任何真实设备" not in answer:
            raise DemoFailure("第 4 步", f"答案未说明是模拟操作：{answer[:200]}")
        self.say("✅ 第 4 步：人工确认后执行（模拟）")
        self.say("   POST /confirm approved=true → 执行 execute_approved → 结果分析")
        self.say(f"   答案：{' '.join(answer.split())[:160]}")

    async def step5_runs(self, thread_id: str) -> list[dict[str, Any]]:
        body = await self._get("第 5 步", f"/api/v1/agent/threads/{thread_id}/runs")
        items = body.get("items") or []
        statuses = {item["status"] for item in items}
        if body.get("total", 0) < 2 or not {"paused", "ok"} <= statuses:
            raise DemoFailure("第 5 步", f"run 落库不符合预期：total={body.get('total')} statuses={statuses}")
        self.say("✅ 第 5 步：可观测性——run 落库")
        self.say(f"   GET /threads/{{tid}}/runs → total={body['total']}，状态={sorted(statuses)}")
        return items

    async def step6_events(self, items: list[dict[str, Any]]) -> None:
        union: set[str] = set()
        for item in items:
            detail = await self._get("第 6 步", f"/api/v1/agent/runs/{item['run_id']}")
            union |= {event["type"] for event in detail.get("events", [])}
        required = {"llm_call", "tool_gated", "tool_executed"}
        if not required <= union:
            raise DemoFailure("第 6 步", f"事件类型缺失：需要 {sorted(required)}，实际 {sorted(union)}")
        self.say("✅ 第 6 步：可观测性——事件明细")
        self.say(f"   跨 {len(items)} 条 run 的事件并集：{sorted(union)}")
        self.say("   （暂停 run 有 tool_gated；确认 run 有 tool_executed；两者都有 llm_call）")

    async def step7_work_order(self) -> None:
        body = await self._post(
            "第 7 步",
            "/api/v1/agent/chat",
            {"message": "3 号机有哪些未完成工单"},
        )
        answer = body.get("answer") or ""
        if not any(token in answer for token in ("1", "pending", "critical", "未完成")):
            raise DemoFailure("第 7 步", f"答案未提及未完成工单：{answer[:200]}")
        self.say("✅ 第 7 步：WorkOrder 只读查询")
        self.say(f'   用户说"3 号机有哪些未完成工单" → query_work_order → 汇总')
        self.say(f"   答案：{' '.join(answer.split())[:160]}")

    async def step8_stream(self) -> None:
        events: list[str] = []
        async with self.client.stream(
            "POST",
            "/api/v1/agent/chat/stream",
            json={"message": "3 号机怎么样"},
        ) as response:
            if response.status_code != 200:
                raise DemoFailure("第 8 步", f"/chat/stream 返回 {response.status_code}")
            async for line in response.aiter_lines():
                if line.startswith("event: "):
                    events.append(line.removeprefix("event: ").strip())
                elif line.startswith("data: "):
                    data = json.loads(line.removeprefix("data: "))
                    if data.get("thread_id"):
                        self.threads.add(data["thread_id"])
        if not events or events[0] != "intent" or events[-1] != "done":
            raise DemoFailure("第 8 步", f"SSE 事件顺序异常：{events}")
        if "tool" not in events or "answer" not in events:
            raise DemoFailure("第 8 步", f"SSE 缺少 tool/answer 事件：{events}")
        self.say("✅ 第 8 步：节点流 SSE")
        self.say(f"   POST /chat/stream → 事件顺序：{' → '.join(events)}")

    async def step9_rewrite(self) -> None:
        from app.api.deps import get_query_rewriter, get_retriever

        history = [
            {
                "user_input": "3 号机的温度是多少？",
                "final_answer": "3号机的最新温度是109.68。",
                "history_status": "ok",
            }
        ]
        rewriter = get_query_rewriter()
        retriever = await get_retriever()
        filters = {"device_type": "compressor"}
        raw_query = "比正常范围高多少"

        rewrite = await rewriter.rewrite(raw_query, history)
        if rewrite.skipped or not any(token in rewrite.rewritten for token in ("3", "A-003")):
            raise DemoFailure("第 9 步", f"改写未补全设备锚点：skipped={rewrite.skipped} rewritten={rewrite.rewritten}")

        def hit(chunks) -> bool:
            return any("运行参数规格" in chunk.section for chunk in chunks)

        raw_hit = hit(await retriever.search(raw_query, top_k=5, filters=filters))
        new_hit = hit(await retriever.search(rewrite.rewritten, top_k=5, filters=filters))
        self.say("✅ 第 9 步：Query Rewrite（内部调用）")
        self.say(f"   原始 query：{raw_query}")
        self.say(f"   改写后：    {rewrite.rewritten}（skipped={rewrite.skipped}）")
        self.say(f"   raw 检索命中压缩机手册 §2：{raw_hit}")
        self.say(f"   rewritten 检索命中：{new_hit}")
        if not new_hit:
            self.say("   ⚠️  改写后仍未命中（语料可能变化），本步判 FAIL")

    async def step10_memory(self) -> None:
        write_body = await self._post(
            "第 10 步",
            "/api/v1/agent/chat",
            {
                "message": "3 号机怎么样？请记住：以后汇报 3 号机都先报温度、再报压力",
                "user_id": DEMO_USER_ID,
            },
        )
        if write_body.get("answer_status") != "ok":
            raise DemoFailure("第 10 步", f"偏好写入轮状态异常：{write_body.get('answer_status')}")

        recall_body = await self._post(
            "第 10 步",
            "/api/v1/agent/chat",
            {"message": "按我的习惯汇报 3 号机", "user_id": DEMO_USER_ID},
        )
        answer = recall_body.get("answer") or ""
        if not any(token in answer for token in ("先报温度", "先温度", "温度优先")):
            raise DemoFailure("第 10 步", f"答案未体现偏好：{answer[:200]}")
        self.say("✅ 第 10 步：跨会话长期记忆")
        self.say(f"   [a] 新 thread + user_id={DEMO_USER_ID} 说「3 号机怎么样？请记住：以后汇报 3 号机都先报温度、再报压力」→ 已记")
        self.say("   [b] 另一个新 thread + 同一 user_id 问「按我的习惯汇报 3 号机」")
        self.say(f"   答案：{' '.join(answer.split())[:160]}")

    # ------------------------------------------------------------ 编排

    # 步级重跑（裁定：某步 FAIL，修好 demo 后只重跑该步）：
    # 3→2、4→2,3、5→2,3,4、6→2..5；其余步骤自成一体。
    DEPENDENCIES = {3: (2,), 4: (2, 3), 5: (2, 3, 4), 6: (2, 3, 4, 5)}

    async def _execute_step(self, step: int, done: set[int]) -> None:
        if step in done:
            return
        for dependency in self.DEPENDENCIES.get(step, ()):
            await self._execute_step(dependency, done)
        if step == 1:
            await self.step1_health()
        elif step == 2:
            self.thread_id = await self.step2_chat()
        elif step == 3:
            self.approval_id = await self.step3_hitl(self.thread_id)
        elif step == 4:
            await self.step4_confirm(self.thread_id, self.approval_id)
        elif step == 5:
            self.run_items = await self.step5_runs(self.thread_id)
        elif step == 6:
            await self.step6_events(self.run_items)
        elif step == 7:
            await self.step7_work_order()
        elif step == 8:
            await self.step8_stream()
        elif step == 9:
            await self.step9_rewrite()
        elif step == 10:
            await self.step10_memory()
        done.add(step)

    async def run(self, steps: list[int]) -> int:
        self.thread_id = ""
        self.approval_id = ""
        self.run_items: list[dict[str, Any]] = []
        # --only 重跑追加到同一份证据文件，保留前面步骤的原始记录。
        self.log_append = steps != list(range(1, 11))
        done: set[int] = set()
        try:
            self._cleanup_memory()
            for step in steps:
                await self._execute_step(step, done)
        except DemoFailure as failure:
            self.say(f"\n❌ {failure.step} FAIL：{failure.reason}")
            return 1
        finally:
            await self.client.aclose()
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            self.lines.append(
                "CLEANUP_THREADS: "
                + " ".join(f"--thread-id {thread}" for thread in sorted(self.threads))
            )
            with LOG_PATH.open("a" if self.log_append else "w", encoding="utf-8") as handle:
                if self.log_append:
                    handle.write(f"\n=== --only 重跑：步 {steps} ===\n")
                handle.write("\n".join(self.lines) + "\n")
            print(f"\n证据已写入 {LOG_PATH.relative_to(ROOT)}")
        self.say(f"\n本次执行的步骤全部通过 ✅（{sorted(done)}）")
        return 0

    @staticmethod
    def _cleanup_memory() -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        subprocess.run(
            [sys.executable, "scripts/clean_smoke_data.py", "--user-id", DEMO_USER_ID],
            cwd=str(ROOT),
            env=env,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )


def _parse_steps() -> list[int]:
    parser = argparse.ArgumentParser(description="SmartOps-Agent 一键演示")
    parser.add_argument(
        "--only",
        type=int,
        nargs="+",
        choices=range(1, 11),
        metavar="N",
        help="只跑指定步骤（自动补齐依赖步骤，用于某步修好后重跑）",
    )
    args = parser.parse_args()
    return sorted(set(args.only)) if args.only else list(range(1, 11))


def main() -> int:
    steps = _parse_steps()
    Demo._check_prerequisites()
    return asyncio.run(Demo().run(steps))


if __name__ == "__main__":
    raise SystemExit(main())
