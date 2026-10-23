"""Agent HTTP 端点：chat + confirm + cancel。

薄路由（AGENTS.md §4 规则 6）：参数校验在 Pydantic，业务判定在图与 Service。
本文件只做四件事——选首轮输入还是续轮输入、检查会话归属、检查 pending、组装响应。

HITL 的三条硬规则：
- pending 只认 `snapshot.interrupts`，不认 `next`（N-9 证伪，docs/hitl-design.md §1）；
- 有 pending 时 chat 返回 409，不允许"发句话把闸门顶掉"；
- confirm/cancel 都走 resume；**绝不**用 aupdate_state 伪造节点完成。
"""

from uuid import uuid4

from fastapi import APIRouter, HTTPException, status

from app.agent.graph import resume_agent
from app.agent.state import new_agent_state, this_turn
from app.api.deps import AgentGraph
from app.core.exceptions import NotFoundError
from app.schemas.agent import (
    AgentCancelRequest,
    AgentChatRequest,
    AgentChatResponse,
    AgentConfirmRequest,
    PendingConfirmation,
)

router = APIRouter(prefix="/agent", tags=["agent"])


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


@router.post("/chat", response_model=AgentChatResponse)
async def chat(request: AgentChatRequest, graph: AgentGraph) -> AgentChatResponse:
    if request.thread_id is None:
        thread_id = uuid4().hex
        # user_id 只在开新会话时写入；之后由 checkpoint 继承（turn_start 不重置）。
        graph_input: dict = new_agent_state(request.message, user_id=request.user_id)
    else:
        thread_id = request.thread_id
        # 先检查再调用：provided-but-unknown 直接 404；有 pending 直接 409。
        # 后者防的是 N-9-D 探针观察到的行为：普通新输入会替换掉旧的 pending。
        snapshot = await _snapshot_or_404(graph, thread_id)
        interrupts = _interrupts(snapshot)
        if interrupts:
            raise _pending_conflict(_to_pending(_pending_value(snapshot)))
        stored_user_id = snapshot.values.get("user_id")
        # 省略 = 继承；显式值必须与 checkpoint 一致（stored None 与显式值也算不同）。
        # 显式不同时拒绝而不是覆盖：否则任何客户端都能靠换 user_id 认领别人的会话记忆。
        if request.user_id is not None and request.user_id != stored_user_id:
            raise _user_conflict()
        # 续轮只传 user_input：不把 user_id 再写一遍，继承语义只有一处来源。
        graph_input = {"user_input": request.message}

    out = await graph.ainvoke(graph_input, _config(thread_id))

    snapshot = await graph.aget_state(_config(thread_id))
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


@router.post("/confirm", response_model=AgentChatResponse)
async def confirm(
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

    out = await resume_agent(
        graph,
        _config(request.thread_id),
        {
            "approval_id": request.approval_id,
            "decision": "approve" if request.approved else "reject",
            "operator": request.operator,
            "comment": request.comment,
        },
    )
    snapshot = await graph.aget_state(_config(request.thread_id))
    if _interrupts(snapshot):
        raise RuntimeError("恢复后仍有待确认操作：每轮最多一个 interrupt 的设计被破坏")
    return _response(request.thread_id, out)


@router.post("/cancel", response_model=AgentChatResponse)
async def cancel(request: AgentCancelRequest, graph: AgentGraph) -> AgentChatResponse:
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

    out = await resume_agent(
        graph,
        _config(request.thread_id),
        {
            "approval_id": request.approval_id,
            "decision": "cancel",
            "operator": None,
            "comment": request.reason,
        },
    )
    snapshot = await graph.aget_state(_config(request.thread_id))
    if _interrupts(snapshot):
        raise RuntimeError("恢复后仍有待确认操作：每轮最多一个 interrupt 的设计被破坏")
    return _response(request.thread_id, out)
