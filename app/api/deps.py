"""API 层依赖：数据库会话注入、HTTP 分页参数契约与 Agent 图的组合根装配。

HTTP 侧用 page/page_size，在此转换为 Service/Repository 的 skip/limit，
使 Service 保持可被 Agent Tool 直接复用的底层查询语义。
"""

from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Query
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import build_agent_graph
from app.core.database import async_session, get_db
from app.core.llm import get_llm

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
DEFAULT_HISTORY_LIMIT = 100
MAX_HISTORY_LIMIT = 500

DbSession = Annotated[AsyncSession, Depends(get_db)]


class PageParams(BaseModel):
    page: int
    page_size: int

    @property
    def skip(self) -> int:
        return (self.page - 1) * self.page_size

    @property
    def limit(self) -> int:
        return self.page_size


async def get_page_params(
    page: int = Query(1, ge=1),
    page_size: int = Query(DEFAULT_PAGE_SIZE, ge=1, le=MAX_PAGE_SIZE),
) -> PageParams:
    return PageParams(page=page, page_size=page_size)


HistoryLimit = Annotated[int, Query(ge=1, le=MAX_HISTORY_LIMIT)]

# --- Agent 图的组合根装配（Day 11；design §0 / §Q4 / §Q5） --------------------
#
# 三件依赖在这里第一次被生产代码显式装配（此前全部调用点在 tests/ 与 evals/）：
# llm 取全项目唯一初始化点 get_llm()（fail-closed），session_factory 取数据库层
# 全局，checkpointer 是本模块持有的进程级单例——记忆在请求间存续的前提。
# 与 evals 的"每条 case 新建 saver"方向相反但不矛盾：隔离单元不同（case vs 进程）。
#
# lru_cache 不缓存异常：缺 Key 时每个请求重试装配并 503，配置补上后自愈。
# 懒构图让 /health 与 LLM 配置解耦（启动期构图会把真 Key 变成跑 pytest 的前置）。
_agent_saver = MemorySaver()


@lru_cache
def get_agent_graph() -> CompiledStateGraph:
    return build_agent_graph(
        llm=get_llm(),
        session_factory=async_session,
        checkpointer=_agent_saver,
    )


AgentGraph = Annotated[CompiledStateGraph, Depends(get_agent_graph)]
