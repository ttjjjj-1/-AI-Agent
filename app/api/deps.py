"""API 层依赖：数据库会话注入、HTTP 分页参数契约与 Agent 图的组合根装配。

HTTP 侧用 page/page_size，在此转换为 Service/Repository 的 skip/limit，
使 Service 保持可被 Agent Tool 直接复用的底层查询语义。
"""

import asyncio
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, Query
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.graph import build_agent_graph
from app.core.config import get_settings
from app.core.database import async_session, get_db
from app.core.llm import chat, get_llm
from app.rag.chunker import load_corpus
from app.rag.embedding import Embedder, ZhipuEmbedder
from app.rag.retriever import InMemoryRetriever, Retriever
from app.rag.rewrite import QueryRewriter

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
# Day 13：这个 saver 同时是 build_agent_graph 自动启用 HITL 的信号
# （hitl=None：有 checkpointer 才挂 interrupt gate；无 saver 的图保持只拦停）。
_agent_saver = MemorySaver()


def set_agent_checkpointer(checkpointer: object) -> None:
    """生产 lifespan 用 PostgresSaver 替换默认 MemorySaver，并清掉旧构图缓存。

    默认 MemorySaver 是**测试/直接构图**的双轨基线：70+ 既有用例继续用它，不连库。
    生产 uvicorn 的 lifespan 在接收请求前调用本函数；若 lifespan 没跑（ASGI 测试
    直接 ainvoke），图仍用内存 checkpointer。
    """
    global _agent_saver
    _agent_saver = checkpointer
    get_agent_graph.cache_clear()


def reset_agent_checkpointer() -> None:
    """lifespan 退出时恢复测试默认值，避免关闭后的池被后续直接构图引用。"""
    set_agent_checkpointer(MemorySaver())


def get_agent_checkpointer() -> object:
    return _agent_saver


# --- RAG 检索装配（Day 12 Step 1C；design §14.3） ----------------------------
#
# 建索引要 await（编码整份语料），所以不能像 get_agent_graph 那样做成 @lru_cache 的
# 同步工厂。用 asyncio.Lock 而不是 lru_cache 的理由很具体：**同步 lru_cache 不阻止
# 并发的首次调用**，两个请求同时进来会各建一次索引，等于把 48 块编码两遍、多花一次
# API 请求——docs/http-endpoint-design.md §Q7 记的是同一个坑。
#
# 双重检查（拿锁后再看一遍）不是优化，是必要的：第一个请求建完释放锁之后，排队到
# 的第二个请求必须直接用现成的索引，而不是再编码一次。
#
# 缺 API Key 时 ZhipuEmbedder 当场 raise（fail-closed，与 get_llm 同构），而这里刻意
# 不缓存失败：配置补上之后下一次调用自愈，不需要重启进程。
_retriever_lock = asyncio.Lock()
_retriever: Retriever | None = None


async def get_retriever() -> Retriever:
    """进程级检索单例：首次调用时读语料、编码、建索引。"""
    global _retriever
    if _retriever is not None:
        return _retriever
    async with _retriever_lock:
        if _retriever is not None:
            return _retriever
        settings = get_settings()
        # 配置从这里注入：app/rag 不得 import app.core（§12.5 决定四），
        # 所以组合根必须显式读一次 settings——这是那条纪律的代价，写在装配点上。
        embedder: Embedder = ZhipuEmbedder(
            api_key=(
                settings.zhipuai_api_key.get_secret_value() if settings.zhipuai_api_key else ""
            ),
            base_url=settings.zhipuai_api_base,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            connect_timeout_s=settings.llm_connect_timeout_s,
            read_timeout_s=settings.llm_read_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        _retriever = await InMemoryRetriever.create(load_corpus().chunks, embedder)
        return _retriever


@lru_cache
def get_query_rewriter() -> QueryRewriter:
    """Day 22：检索前置改写器。app/rag 不 import app.core（§12.5 决定四），
    所以模型调用在这里装配成 `complete(system, user)` 注入进去。"""
    settings = get_settings()

    async def complete(system: str, user: str) -> str:
        return await chat(get_llm(), system=system, user=user, model=settings.llm_model)

    return QueryRewriter(complete)


@lru_cache
def get_agent_graph() -> CompiledStateGraph:
    return build_agent_graph(
        llm=get_llm(),
        session_factory=async_session,
        checkpointer=_agent_saver,
        # 传的是**工厂函数本身**而不是索引实例：构图期不编码，第一轮真的用到检索才付钱。
        retriever_provider=get_retriever,
        rewriter=get_query_rewriter(),
        # C 线路由在请求结束后用这个工厂写 AgentRun/AgentEvent；图只把它挂成属性。
        observability_factory=async_session,
    )


AgentGraph = Annotated[CompiledStateGraph, Depends(get_agent_graph)]
