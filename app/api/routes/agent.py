"""Agent HTTP 端点：chat + confirm + cancel。

薄路由（AGENTS.md §4 规则 6）：参数校验在 Pydantic，业务判定在图与 Service。
本文件只做四件事——选首轮输入还是续轮输入、检查会话归属、检查 pending、组装响应。

HITL 的三条硬规则：
- pending 只认 `snapshot.interrupts`，不认 `next`（N-9 证伪，docs/hitl-design.md §1）；
- 有 pending 时 chat 返回 409，不允许"发句话把闸门顶掉"；
- confirm/cancel 都走 resume；**绝不**用 aupdate_state 伪造节点完成。

Day 15：每次真正进入图的调用都包在 `use_trace` 里，结束后把 run 与事件交给
observability_service 落库。图是唯一装配点，所以观测开关挂在编译图对象上
（`_smartops_observability_factory`）；没有这个属性的图（fake/测试）完全跳过。
记录失败一律 fail-open：可观测性不是业务前置条件。
"""

import json
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import StreamingResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import resume_agent
from app.agent.state import new_agent_state, this_turn
from app.api.deps import AgentGraph, DbSession
from app.core.exceptions import NotFoundError
from app.observability.assistant_content import (
    AssistantContent,
    InMemoryAssistantContent,
    use_assistant_content,
)
from app.observability.trace_store import InMemoryTrace, TraceEvent, use_trace
from app.schemas.agent import (
    AgentCancelRequest,
    AgentChatRequest,
    AgentChatResponse,
    AgentConfirmRequest,
    PendingConfirmation,
)
from app.services import observability_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["agent"])

# G-3：锁竞争与"没有 pending"/"approval_id 不匹配"必须可区分。
LOCK_CONTENTION_CODE = "confirmation_in_progress"


def _requires_thread_lock(graph: AgentGraph) -> bool:
    """只有生产 AsyncPostgresSaver 才走 DB 锁；MemorySaver/fake 保持 no-op。"""
    return isinstance(getattr(graph, "checkpointer", None), AsyncPostgresSaver)


async def _acquire_thread_lock(db: AsyncSession, thread_id: str) -> bool:
    """在当前事务里尝试拿 thread 级 advisory xact lock。

    `pg_try_` 立即返回：拿不到就 409，不排队等 LLM 时长。锁随事务 commit/rollback
    自动释放，不依赖显式 unlock，也不会随连接回池泄漏。
    """
    result = await db.execute(
        text(
            "SELECT pg_try_advisory_xact_lock("
            "hashtextextended(:thread_id, 0))"
        ),
        {"thread_id": thread_id},
    )
    return bool(result.scalar_one())


def _lock_conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": LOCK_CONTENTION_CODE,
            "message": "该会话正在处理另一个确认，请稍后重试",
        },
    )


@dataclass(frozen=True)
class _ObservedRun:
    """一次图调用的观测句柄：图已经跑完，事件还只在内存里。"""

    run_id: str
    thread_id: str
    started_at: datetime
    events: list[TraceEvent]


async def _invoke(
    graph: AgentGraph, payload: dict, thread_id: str, *, resume: bool = False
) -> tuple[dict, _ObservedRun | None]:
    """执行一次图调用；只有启用观测时才创建 trace 与句柄。"""
    if getattr(graph, "_smartops_observability_factory", None) is None:
        # fake 图 / 测试未启用观测：完全跳过，不建 trace、不建 DB 会话。
        if resume:
            return await resume_agent(graph, _config(thread_id), payload), None
        return await graph.ainvoke(payload, _config(thread_id)), None

    run_id = uuid4().hex
    started_at = datetime.now(timezone.utc)
    trace = InMemoryTrace()
    with use_trace(trace):
        if resume:
            out = await resume_agent(graph, _config(thread_id), payload)
        else:
            out = await graph.ainvoke(payload, _config(thread_id))
    # trace.events 返回副本，绑定到句柄上供落库使用。
    return out, _ObservedRun(run_id, thread_id, started_at, trace.events)


async def _record_run(
    graph: AgentGraph,
    run: _ObservedRun | None,
    out: dict,
    snapshot,
    *,
    status_override: str | None = None,
) -> None:
    """在响应组装前落库；任何异常只记日志，绝不改变响应/状态码（fail-open）。"""
    if run is None:
        return
    factory = getattr(graph, "_smartops_observability_factory", None)
    if factory is None:
        return
    try:
        if status_override is not None:
            run_status = status_override
        elif _interrupts(snapshot):
            run_status = "paused"
        elif this_turn(out, "errors"):
            run_status = "failed"
        else:
            run_status = "ok"
        async with factory() as session:
            await observability_service.record_run(
                session,
                run_id=run.run_id,
                thread_id=run.thread_id,
                status=run_status,
                started_at=run.started_at,
                ended_at=datetime.now(timezone.utc),
                final_answer=out.get("final_answer") or None,
                errors=this_turn(out, "errors"),
                tool_round=out.get("tool_round", 0),
                events=run.events,
            )
    except Exception:
        logger.exception("agent run 记录失败（已忽略）run_id=%s", run.run_id)


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}


def _interrupts(snapshot) -> tuple:
    return tuple(getattr(snapshot, "interrupts", ()) or ())


def _pending_value(snapshot) -> dict:
    """取出唯一 pending 的载荷；数量不是 1 就说明不变量被破坏，绝不猜。"""
    interrupts = _interrupts(snapshot)
    if len(interrupts) != 1:
        raise RuntimeError(f"期望恰好 1 个 pending interrupt，实际 {len(interrupts)} 个")
    value = interrupts[0].value
    if not isinstance(value, dict):
        raise RuntimeError("pending interrupt 的载荷不是 dict")
    return value


def _to_pending(value: dict) -> PendingConfirmation:
    return PendingConfirmation(
        approval_id=str(value["approval_id"]),
        tool=str(value["tool"]),
        args=dict(value.get("args") or {}),
        summary=str(value["summary"]),
    )


async def _snapshot_or_404(graph: AgentGraph, thread_id: str):
    snapshot = await graph.aget_state(_config(thread_id))
    if not snapshot.values:
        raise NotFoundError("Session", thread_id)
    return snapshot


def _response(thread_id: str, out: dict) -> AgentChatResponse:
    errors = this_turn(out, "errors")
    answer = out.get("final_answer") or None
    return AgentChatResponse(
        thread_id=thread_id,
        answer=answer,
        answer_status="ok" if (answer and not errors) else "failed",
        errors=errors,
    )


def _pending_conflict(pending: PendingConfirmation) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "confirmation_pending",
            "pending_confirmation": pending.model_dump(),
        },
    )


def _user_conflict() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": "user_id_mismatch",
            "message": "user_id 与该会话已记录的归属不一致；省略 user_id 沿用原会话，或开新会话",
        },
    )


async def _prepare_chat(
    request: AgentChatRequest, graph: AgentGraph
) -> tuple[str, dict, PendingConfirmation | None]:
    """chat 与 chat/stream 共用的预检：只做判断，不调用图。

    返回 (thread_id, graph_input, 已存在的 pending)。pending 由调用方决定形态：
    /chat 仍返回 409，/chat/stream 走流内 pending_confirmation 事件。
    """
    if request.thread_id is None:
        thread_id = uuid4().hex
        # user_id 只在开新会话时写入；之后由 checkpoint 继承（turn_start 不重置）。
        return thread_id, new_agent_state(request.message, user_id=request.user_id), None

    thread_id = request.thread_id
    # 先检查再调用：provided-but-unknown 直接 404；有 pending 直接返回给调用方。
    # 后者防的是 N-9-D 探针观察到的行为：普通新输入会替换掉旧的 pending。
    snapshot = await _snapshot_or_404(graph, thread_id)
    if _interrupts(snapshot):
        return thread_id, {}, _to_pending(_pending_value(snapshot))
    stored_user_id = snapshot.values.get("user_id")
    # 省略 = 继承；显式值必须与 checkpoint 一致（stored None 与显式值也算不同）。
    # 显式不同时拒绝而不是覆盖：否则任何客户端都能靠换 user_id 认领别人的会话记忆。
    if request.user_id is not None and request.user_id != stored_user_id:
        raise _user_conflict()
    # 续轮只传 user_input：不把 user_id 再写一遍，继承语义只有一处来源。
    return thread_id, {"user_input": request.message}, None


@router.post("/chat", response_model=AgentChatResponse)
async def chat(request: AgentChatRequest, graph: AgentGraph) -> AgentChatResponse:
    thread_id, graph_input, pending = await _prepare_chat(request, graph)
    if pending is not None:
        raise _pending_conflict(pending)

    out, observed = await _invoke(graph, graph_input, thread_id)

    snapshot = await graph.aget_state(_config(thread_id))
    await _record_run(graph, observed, out, snapshot)
    if _interrupts(snapshot):
        # pending 时不许回上一轮的 final_answer（turn_start 不重置它）。
        return AgentChatResponse(
            thread_id=thread_id,
            answer=None,
            answer_status="pending_confirmation",
            errors=this_turn(out, "errors"),
            pending_confirmation=_to_pending(_pending_value(snapshot)),
        )

    return _response(thread_id, out)


# --- Day 19：节点流 SSE ------------------------------------------------------
#
# 事件源是 graph.astream(stream_mode="updates")，但每个节点更新只取白名单字段，
# 绝不把 observations / tool_inputs / 完整工具结果原样转发。工具的状态来自本请求
# 的 TraceEvent（同一条请求内的旁路），assistant_content 来自 R5 的旁路收集器。

_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}
_TOOL_EVENT_NODES = frozenset({"executor", "propose_control", "execute_approved"})


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _content_for(items: list[AssistantContent], node: str) -> str | None:
    for item in reversed(items):
        if item.node == node:
            return item.content
    return None


def _tool_calls_from_events(events: list[TraceEvent]) -> list[dict]:
    """只保留白名单字段；同一次调用可能同时有 requested/gated 或 executed。"""
    seen: set[tuple] = set()
    calls: list[dict] = []
    for event in events:
        if event.type not in ("tool_executed", "tool_gated"):
            continue
        key = (event.node, event.tool, event.call_id, event.status)
        if key in seen:
            continue
        seen.add(key)
        calls.append(
            {
                "node": event.node,
                "tool": event.tool,
                "status": event.status,
                "round": event.round,
                "call_id": event.call_id,
            }
        )
    return calls


async def _record_stream_failure(
    graph: AgentGraph, run_id: str, thread_id: str, started_at: datetime, trace: InMemoryTrace
) -> None:
    """断连/异常路径也要落 run：状态强制 failed，避免半份数据被记成 ok。"""
    try:
        snapshot = await graph.aget_state(_config(thread_id))
        out = snapshot.values or {}
        await _record_run(
            graph,
            _ObservedRun(run_id, thread_id, started_at, trace.events),
            out,
            snapshot,
            status_override="failed",
        )
    except Exception:
        logger.exception("agent run 记录失败（流式异常/断开）thread_id=%s", thread_id)


async def _stream_chat(
    graph: AgentGraph, graph_input: dict, thread_id: str
) -> AsyncIterator[str]:
    run_id = uuid4().hex
    started_at = datetime.now(timezone.utc)
    trace = InMemoryTrace()
    contents = InMemoryAssistantContent()
    trace_cursor = 0
    content_cursor = 0
    recorded = False
    try:
        with use_trace(trace), use_assistant_content(contents):
            async for chunk in graph.astream(
                graph_input, _config(thread_id), stream_mode="updates"
            ):
                new_trace = trace.events[trace_cursor:]
                trace_cursor += len(new_trace)
                new_contents = contents.items[content_cursor:]
                content_cursor += len(new_contents)
                if not isinstance(chunk, dict):
                    continue
                for node, update in chunk.items():
                    if node == "__interrupt__" or not isinstance(update, dict):
                        continue
                    if node == "intent":
                        yield _sse(
                            "intent",
                            {
                                "thread_id": thread_id,
                                "intent": update.get("intent"),
                                "device_id": update.get("device_id"),
                                "assistant_content": _content_for(new_contents, "intent"),
                            },
                        )
                    elif node in _TOOL_EVENT_NODES:
                        for call in _tool_calls_from_events(new_trace):
                            yield _sse(
                                "tool",
                                {
                                    "thread_id": thread_id,
                                    **call,
                                    "assistant_content": _content_for(new_contents, node),
                                },
                            )

        snapshot = await graph.aget_state(_config(thread_id))
        out = snapshot.values or {}
        await _record_run(
            graph,
            _ObservedRun(run_id, thread_id, started_at, trace.events),
            out,
            snapshot,
        )
        recorded = True

        if _interrupts(snapshot):
            pending = _to_pending(_pending_value(snapshot))
            yield _sse(
                "pending_confirmation",
                {
                    "thread_id": thread_id,
                    "pending_confirmation": pending.model_dump(),
                },
            )
            yield _sse(
                "done",
                {"thread_id": thread_id, "answer_status": "pending_confirmation"},
            )
            return

        response = _response(thread_id, out)
        yield _sse("answer", response.model_dump())
        yield _sse(
            "done",
            {"thread_id": thread_id, "answer_status": response.answer_status},
        )
    except Exception:
        logger.exception("agent 流式执行失败 thread_id=%s", thread_id)
        if not recorded:
            await _record_stream_failure(graph, run_id, thread_id, started_at, trace)
            recorded = True
        failed = AgentChatResponse(
            thread_id=thread_id,
            answer=None,
            answer_status="failed",
            errors=["流式执行失败"],
            pending_confirmation=None,
        )
        yield _sse("answer", failed.model_dump())
        yield _sse("done", {"thread_id": thread_id, "answer_status": "failed"})
    finally:
        if not recorded:
            await _record_stream_failure(graph, run_id, thread_id, started_at, trace)


def _pending_stream_response(
    thread_id: str, pending: PendingConfirmation
) -> StreamingResponse:
    async def events() -> AsyncIterator[str]:
        yield _sse(
            "pending_confirmation",
            {"thread_id": thread_id, "pending_confirmation": pending.model_dump()},
        )
        yield _sse(
            "done", {"thread_id": thread_id, "answer_status": "pending_confirmation"}
        )

    return StreamingResponse(
        events(), media_type="text/event-stream", headers=_SSE_HEADERS
    )


@router.post("/chat/stream", response_class=StreamingResponse)
async def chat_stream(
    request: AgentChatRequest, graph: AgentGraph
) -> StreamingResponse:
    thread_id, graph_input, pending = await _prepare_chat(request, graph)
    if pending is not None:
        return _pending_stream_response(thread_id, pending)
    return StreamingResponse(
        _stream_chat(graph, graph_input, thread_id),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


async def _confirm_core(
    request: AgentConfirmRequest, graph: AgentGraph
) -> AgentChatResponse:
    snapshot = await _snapshot_or_404(graph, request.thread_id)
    interrupts = _interrupts(snapshot)
    if not interrupts:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="没有待确认的操作"
        )
    pending = _to_pending(_pending_value(snapshot))
    if request.approval_id != pending.approval_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="确认凭据与待确认操作不匹配"
        )

    out, observed = await _invoke(
        graph,
        {
            "approval_id": request.approval_id,
            "decision": "approve" if request.approved else "reject",
            "operator": request.operator,
            "comment": request.comment,
        },
        request.thread_id,
        resume=True,
    )
    snapshot = await graph.aget_state(_config(request.thread_id))
    await _record_run(graph, observed, out, snapshot)
    if _interrupts(snapshot):
        raise RuntimeError("恢复后仍有待确认操作：每轮最多一个 interrupt 的设计被破坏")
    return _response(request.thread_id, out)


async def _cancel_core(
    request: AgentCancelRequest, graph: AgentGraph
) -> AgentChatResponse:
    snapshot = await _snapshot_or_404(graph, request.thread_id)
    interrupts = _interrupts(snapshot)
    if not interrupts:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="没有待确认的操作"
        )
    pending = _to_pending(_pending_value(snapshot))
    if request.approval_id != pending.approval_id:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="确认凭据与待确认操作不匹配"
        )

    out, observed = await _invoke(
        graph,
        {
            "approval_id": request.approval_id,
            "decision": "cancel",
            "operator": None,
            "comment": request.reason,
        },
        request.thread_id,
        resume=True,
    )
    snapshot = await graph.aget_state(_config(request.thread_id))
    await _record_run(graph, observed, out, snapshot)
    if _interrupts(snapshot):
        raise RuntimeError("恢复后仍有待确认操作：每轮最多一个 interrupt 的设计被破坏")
    return _response(request.thread_id, out)


@router.post("/confirm", response_model=AgentChatResponse)
async def confirm(
    request: AgentConfirmRequest, graph: AgentGraph, db: DbSession
) -> AgentChatResponse:
    if not _requires_thread_lock(graph):
        return await _confirm_core(request, graph)
    async with db.begin():
        if not await _acquire_thread_lock(db, request.thread_id):
            raise _lock_conflict()
        # 拿锁后由 core 重新读 snapshot/pending；不能先读再锁。
        return await _confirm_core(request, graph)


@router.post("/cancel", response_model=AgentChatResponse)
async def cancel(
    request: AgentCancelRequest, graph: AgentGraph, db: DbSession
) -> AgentChatResponse:
    if not _requires_thread_lock(graph):
        return await _cancel_core(request, graph)
    async with db.begin():
        if not await _acquire_thread_lock(db, request.thread_id):
            raise _lock_conflict()
        return await _cancel_core(request, graph)
