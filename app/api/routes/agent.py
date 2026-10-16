"""Agent HTTP 端点：POST /api/v1/agent/chat。

薄路由（AGENTS.md §4 规则 6）：参数校验在 Pydantic，业务判定在图与 Service。
本文件只做三件事——选首轮输入还是续轮输入、存在性检查、组装响应。
响应里的 errors 经 state.this_turn 切"本轮"切片——与 turn_end 的失败判定
是同一实现（收口纪律；口径与测试见 docs/http-endpoint-design.md §Q6）。
"""

from uuid import uuid4

from fastapi import APIRouter

from app.agent.state import new_agent_state, this_turn
from app.api.deps import AgentGraph
from app.core.exceptions import NotFoundError
from app.schemas.agent import AgentChatRequest, AgentChatResponse

router = APIRouter(prefix="/agent", tags=["agent"])


@router.post("/chat", response_model=AgentChatResponse)
async def chat(request: AgentChatRequest, graph: AgentGraph) -> AgentChatResponse:
    if request.thread_id is None:
        thread_id = uuid4().hex
        graph_input: dict = new_agent_state(request.message)
    else:
        thread_id = request.thread_id
        # 先检查再调用：provided-but-unknown 直接 404，不实化仅含 user_input 的
        # 半状态 checkpoint（design Q3）。aget_state().values 为空 ⇔ thread 不存在。
        snapshot = await graph.aget_state(_config(thread_id))
        if not snapshot.values:
            raise NotFoundError("Session", thread_id)
        graph_input = {"user_input": request.message}

    out = await graph.ainvoke(graph_input, _config(thread_id))

    errors = this_turn(out, "errors")
    answer = out.get("final_answer") or None
    return AgentChatResponse(
        thread_id=thread_id,
        answer=answer,
        # "本轮产物能不能直接用"（Q6）：answer 空也走 failed，但 HTTP 仍 200。
        answer_status="ok" if (answer and not errors) else "failed",
        errors=errors,
    )


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}}
