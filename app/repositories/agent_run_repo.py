from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent_run import AgentEvent, AgentRun
from app.observability.trace_store import TraceEvent


async def add_run(db: AsyncSession, run: AgentRun) -> AgentRun:
    db.add(run)
    await db.flush()
    return run


async def add_events(
    db: AsyncSession, run_id: str, events: Sequence[TraceEvent]
) -> None:
    db.add_all(
        [
            AgentEvent(
                run_id=run_id,
                seq=index,
                type=event.type,
                node=event.node,
                round=event.round,
                tool=event.tool,
                call_id=event.call_id,
                status=event.status,
                latency_ms=event.latency_ms,
                prompt_tokens=event.prompt_tokens,
                completion_tokens=event.completion_tokens,
                finish_reason=event.finish_reason,
                result_bytes=event.result_bytes,
                payload=event.payload,
            )
            for index, event in enumerate(events, start=1)
        ]
    )
    await db.flush()


async def get_run(db: AsyncSession, run_id: str) -> AgentRun | None:
    return await db.get(AgentRun, run_id)


async def list_runs(
    db: AsyncSession, thread_id: str, *, skip: int, limit: int
) -> list[AgentRun]:
    result = await db.execute(
        select(AgentRun)
        .where(AgentRun.thread_id == thread_id)
        .order_by(AgentRun.started_at.desc(), AgentRun.run_id.desc())
        .offset(skip)
        .limit(limit)
    )
    return [*result.scalars().all()]


async def count_runs(db: AsyncSession, thread_id: str) -> int:
    result = await db.execute(
        select(func.count()).select_from(AgentRun).where(AgentRun.thread_id == thread_id)
    )
    return int(result.scalar_one())


async def list_events(db: AsyncSession, run_id: str) -> list[AgentEvent]:
    result = await db.execute(
        select(AgentEvent)
        .where(AgentEvent.run_id == run_id)
        .order_by(AgentEvent.seq)
    )
    return [*result.scalars().all()]
