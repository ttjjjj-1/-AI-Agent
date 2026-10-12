"""API 层依赖：数据库会话注入与 HTTP 分页参数契约。

HTTP 侧用 page/page_size，在此转换为 Service/Repository 的 skip/limit，
使 Service 保持可被 Agent Tool 直接复用的底层查询语义。
"""

from typing import Annotated

from fastapi import Depends, Query
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db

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
