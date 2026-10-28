"""知识库检索 Tool（Day 12 Step 1C）。

分层（AGENTS.md §4）：本模块只往两处去——`app.rag`（检索能力）与 `app.services`（设备
档案）。不写 SQL、不 import `app.core.database`、不碰 Repository/ORM。

**为什么有一条 `device_id` 通道**：docs/rag-design.md §8.3 的 K-3 记下，库里五类机型
共用同一套数值分布（温度 43–110 °C、压力 2.2–2.8 MPa、振动 0.4–0.6 mm/s 全都一样），
所以"电机手册的阈值被召回给压缩机的问题"是真实缺陷，不是理论风险。而"3 号机的温度比
正常范围高多少"这句话里**根本没有机型信息**——让模型传 `device_type` 等于让它在猜，
且猜错的形状是"召回看起来正常"。所以机型由代码查库得到：Tool → Service → Repository。

`device_type` 参数保留是给"题面自己写了机型"的问法（层 1 那 59 条问答对的大多数）。
两个同时给时 `device_id` 赢，理由见 §14.3。
"""

from typing import Any, Literal, Sequence

from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.rag.retriever import Retriever
from app.rag.rewrite import QUERY_LIMIT, QueryRewrite, QueryRewriter
from app.services import device_service

# 与层 1 的 KPI 口径同值（docs/rag-design.md §7.2）。刻意不做成入参：让模型调 k 会把
# "检索命中率"变成两个不可比的数，而它并没有判断"k 该取几"的依据。
TOP_K = 5

# 取值域 = scripts/init_data.py 的 DEVICE_TYPES，也与语料 front matter 的 device_type 对齐。
DeviceTypeName = Literal["compressor", "motor", "pump", "valve", "sensor"]


class KnowledgeSearchParams(BaseModel):
    """模型可见的四个参数。没有 `top_k`，也没有自由 `filters`——见 §14.1。

    未知键会被 Pydantic 拒掉，所以模型拼不出"过滤条件写错却静默放宽召回"那种结果。
    """

    query: str = Field(min_length=2, max_length=200)
    device_id: int | None = Field(default=None, ge=1)
    device_type: DeviceTypeName | None = None
    alarm_code: str | None = Field(default=None, pattern=r"^ALM-[A-Z]\d{3}$")


async def search_knowledge_tool(
    query: str,
    retriever: Retriever,
    session_factory: async_sessionmaker[AsyncSession],
    *,
    device_id: int | None = None,
    device_type: str | None = None,
    alarm_code: str | None = None,
    top_k: int = TOP_K,
    rewriter: QueryRewriter | None = None,
    history: Sequence[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """检索知识库，返回可直接引用的段落。只读操作。

    查不到设备时**让 Service 的 DeviceNotFoundError 往外抛**，不降级成"不过滤检索"：
    降级会返回一批看起来能答问题的块，把错误藏进召回里，比一次失败难发现得多。

    Day 22：检索前先做 Query Rewrite（工具内收口，规则先判、LLM 后补）。改写器与
    history 由依赖注入而来；两者都没装配时如实记 `rewriter_unconfigured`，检索仍走
    原 query——改写是增强，不对检索行使否决权。
    """
    if rewriter is None:
        rewrite = QueryRewrite(
            original=query[:QUERY_LIMIT],
            rewritten=query[:QUERY_LIMIT],
            skipped=True,
            reason="rewriter_unconfigured",
        )
    else:
        rewrite = await rewriter.rewrite(query, history or [])

    filters: dict[str, Any] = {}
    device_type_source = "none"

    if device_id is not None:
        async with session_factory() as session:
            device = await device_service.get_device_or_raise(session, device_id)
        # 库里这个字段叫 `type`，检索侧的过滤键叫 `device_type`——两处名字不同是历史
        # 事实，写错会被 retriever 的未知键守卫当场 raise（那是有意为之的兜底）。
        filters["device_type"] = device.type
        device_type_source = "device_id"
    elif device_type is not None:
        filters["device_type"] = device_type
        device_type_source = "model"

    if alarm_code is not None:
        filters["alarm_code"] = alarm_code

    chunks = await retriever.search(rewrite.rewritten, top_k=top_k, filters=filters)
    results = [
        {
            "doc_title": chunk.doc_title,
            "source_file": chunk.source_file,
            "section": chunk.section,
            "device_type": list(chunk.device_type),
            "alarm_code": list(chunk.alarm_code),
            # 合成标记必须透出：AGENTS.md §13 要求合成来源可辨识，而"并给出引用来源"
            # 是 docs/cross-turn-eval-design.md §8.1 的验收词。
            "synthetic": chunk.synthetic,
            "text": chunk.text,
        }
        for chunk in chunks
    ]
    return {
        "retrieved": len(results),
        "applied_filters": dict(filters),
        "device_type_source": device_type_source,
        # 给模型和用户看的"改写前 → 改写后"，**不是审计记录**：只留最近一次、不含
        # history 原文；审计请看 tool_inputs / tool_executed 事件。
        "query_rewrite": rewrite.as_dict(),
        "results": results,
        "note": (
            ""
            if results
            else "知识库中未召回到与该问题相关的段落；原因可能是语料确实没有覆盖，"
            "也可能是过滤条件过窄——两者都不是「平台没有这条数据」的证据"
        ),
    }
