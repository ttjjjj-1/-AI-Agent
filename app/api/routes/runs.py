"""Agent run 可观测性查询端点（只读）。

薄路由（AGENTS.md §4 规则 6）：参数校验交给 Path/PageParams，查询与 404 判定在
Service。写入不在这里——run 由 chat/confirm/cancel 在每次真实图调用后记录。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Path

from app.api.deps import DbSession, PageParams, get_page_params
from app.core.exceptions import NotFoundError
from app.schemas.agent import THREAD_ID_PATTERN
from app.schemas.run import (
    AgentEventResponse,
    AgentRunDetail,
    AgentRunListResponse,
    AgentRunSummary,
)
from app.services import observability_service

# 与 run_id 的生成方（uuid4().hex）一致；不是安全边界，只拒绝明显非法的查询。
RUN_ID_PATTERN = r"^[0-9a-f]{32}$"

router = APIRouter(prefix="/agent", tags=["agent-runs"])


@router.get("/threads/{thread_id}/runs", response_model=AgentRunListResponse)
async def list_thread_runs(
    db: DbSession,
    thread_id: Annotated[str, Path(pattern=THREAD_ID_PATTERN)],
    params: Annotated[PageParams, Depends(get_page_params)],
) -> AgentRunListResponse:
    """某会话的 run 列表，按开始时间倒序；未知 thread 返回空列表而不是 404。"""
    items, total = await observability_service.list_runs(
        db, thread_id, skip=params.skip, limit=params.limit
    )
    return AgentRunListResponse(
        items=[AgentRunSummary.model_validate(item) for item in items],
        total=total,
        page=params.page,
        page_size=params.page_size,
    )


@router.get("/runs/{run_id}", response_model=AgentRunDetail)
async def get_run(
    db: DbSession,
    run_id: Annotated[str, Path(pattern=RUN_ID_PATTERN)],
) -> AgentRunDetail:
    detail = await observability_service.get_run_detail(db, run_id)
    if detail is None:
        # 复用既有 NotFoundError → 404 处理器，错误文案与其他资源一致。
        raise NotFoundError("AgentRun", run_id)
    run, events = detail
    summary = AgentRunSummary.model_validate(run)
    return AgentRunDetail(
        **summary.model_dump(),
        events=[AgentEventResponse.model_validate(event) for event in events],
    )
