"""清理真机冒烟残留：按 thread_id 删 agent_runs/agent_events，按 user_id 删 user_memory。

只删除显式传入的 ID；不碰其它会话/用户。示例：
    PYTHONPATH=. python scripts/clean_smoke_data.py \
      --thread-id <smoke-thread> --user-id eval-user-cs1
"""

from __future__ import annotations

import argparse
import asyncio

from sqlalchemy import delete, select

from app.core.database import async_session, engine
from app.models.agent_run import AgentEvent, AgentRun
from app.models.user_memory import UserMemory


async def main(thread_ids: list[str], user_ids: list[str]) -> int:
    async with async_session() as session:
        run_ids: list[str] = []
        if thread_ids:
            result = await session.execute(
                select(AgentRun.run_id).where(AgentRun.thread_id.in_(thread_ids))
            )
            run_ids = [*result.scalars().all()]

        events_deleted = 0
        if run_ids:
            result = await session.execute(
                delete(AgentEvent).where(AgentEvent.run_id.in_(run_ids))
            )
            events_deleted = result.rowcount or 0

        runs_deleted = 0
        if thread_ids:
            result = await session.execute(
                delete(AgentRun).where(AgentRun.thread_id.in_(thread_ids))
            )
            runs_deleted = result.rowcount or 0

        user_memory_deleted = 0
        if user_ids:
            result = await session.execute(
                delete(UserMemory).where(UserMemory.user_id.in_(user_ids))
            )
            user_memory_deleted = result.rowcount or 0

        await session.commit()

    await engine.dispose()
    print(
        f"runs_deleted={runs_deleted} events_deleted={events_deleted} "
        f"user_memory_deleted={user_memory_deleted}"
    )
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="清理冒烟产生的 run/event/记忆行")
    parser.add_argument("--thread-id", action="append", default=[], help="要清理的 thread_id，可重复")
    parser.add_argument("--user-id", action="append", default=[], help="要清理记忆的 user_id，可重复")
    args = parser.parse_args()
    if not args.thread_id and not args.user_id:
        parser.error("至少给一个 --thread-id 或 --user-id")
    raise SystemExit(asyncio.run(main(args.thread_id, args.user_id)))
