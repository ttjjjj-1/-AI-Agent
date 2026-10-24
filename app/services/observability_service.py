"""可观测性写入/查询 Service：事务边界在这里，Repository 不 commit。"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentEvent, AgentRun
from app.observability.trace_store import TraceEvent
from app.repositories import agent_run_repo


def _errors_excerpt(errors: Sequence[str]) -> str | None:
    if not errors:
        return None
    return " | ".join(errors)[:1000]


async def record_run(
    db: AsyncSession,
    *,
    run_id: str,
    thread_id: str,
    status: str,
    started_at: datetime,
    ended_at: datetime,
    final_answer: str | None,
    errors: Sequence[str],
    tool_round: int,
    events: Sequence[TraceEvent],
) -> AgentRun:
    """写入一次 run 及事件；失败回滚，绝不留下半条 run。"""
    run = AgentRun(
        run_id=run_id,
        thread_id=thread_id,
        status=status,
        started_at=started_at,
        ended_at=ended_at,
        final_answer=final_answer,
        errors_count=len(errors),
        errors_excerpt=_errors_excerpt(errors),
        tool_round=tool_round,
    )
    try:
        await agent_run_repo.add_run(db, run)
        await agent_run_repo.add_events(db, run_id, events)
        await db.commit()
        return run
    except Exception:
        await db.rollback()
        raise


async def get_run_detail(
    db: AsyncSession, run_id: str
) -> tuple[AgentRun, list[AgentEvent]] | None:
    run = await agent_run_repo.get_run(db, run_id)
    if run is None:
        return None
    return run, await agent_run_repo.list_events(db, run_id)


async def list_runs(
    db: AsyncSession, thread_id: str, *, skip: int, limit: int
) -> tuple[list[AgentRun], int]:
    items = await agent_run_repo.list_runs(db, thread_id, skip=skip, limit=limit)
    total = await agent_run_repo.count_runs(db, thread_id)
    return items, total
