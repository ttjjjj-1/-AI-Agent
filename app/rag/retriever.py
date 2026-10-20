"""检索层接口 + 内存实现（Day 12 Step 1A，零真机）。

`Retriever` 是 docs/rag-design.md §6.1 定的那条可替换边界：Tool 层与 RAG 内部只依赖
`search(query, top_k, filters) -> list[Chunk]`，不依赖任何具体向量存储。1A 只实现
`InMemoryRetriever`（48 块全量载入 + 纯 Python 余弦）；将来加 `MilvusRetriever` 时改的是
组合根装配点，Tool 契约、Agent 图、评测集都不动——§11.7.5 那张"哪些不改"表整列都以这层
抽象存在为前提。

**排序用余弦，不是点积**：点积会偏向模长大的向量，一个"话多"的段落会仅因为长而挤掉更贴题的
短段落。余弦把模长除掉，只比方向。`Embedder` 不保证返回单位向量（真实模型尤其不保证），
所以这个选择在换 embedding 时仍然成立。

**filters 的语义差异是刻意的，两处规则不同**：

| 键 | 匹配规则 | 为什么 |
|---|---|---|
| `device_type` | 交集非空 **或** 该块是 `["common"]` | `common` 是语料里**显式声明的适用范围**（"全机型通用"）。按机型过滤时若把《告警码手册》《故障诊断决策树》这类通用文档挡掉，"ALM-T001 的未恢复口径"这种带机型上下文的问题就查不到答案了——那是真实缺陷，不是测试偏好 |
| `alarm_code` | 严格交集 | 空列表在这里只表示"这块没标注码"，不等于"适用所有码"。语料里绝大多数块都没有码，照 `device_type` 那样放行空值，按码过滤就形同虚设 |

其余键（`source_file` / `doc_title` / `section` / `synthetic`）是等值匹配。过滤值给列表时按
"任一命中"处理。**未知键直接报错，不静默忽略**：拼错的键若被当成"没有过滤条件"，结果看起来
正常而实际上悄悄放宽了召回，是最难归因的一类假绿。
"""

import math
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from typing import Any

from app.rag.embedding import Embedder
from app.rag.types import Chunk

# 允许出现在 filters 里的键。加字段要同时改语料、元数据设计与这张表（§5.3）。
FILTER_KEYS = frozenset(
    {"device_type", "alarm_code", "source_file", "doc_title", "section", "synthetic"}
)
# 块的 device_type 含这个值时表示"全机型通用"，不受机型过滤排除。
COMMON_SCOPE = "common"


class Retriever(ABC):
    """检索能力抽象。实现必须把 filters 下推到候选集，而不是收下之后不用。"""

    @abstractmethod
    async def search(
        self,
        query: str,
        top_k: int = 5,
        filters: Mapping[str, Any] | None = None,
    ) -> list[Chunk]:
        """返回按相关度从高到低排列的块，长度不超过 `top_k`。

        顺序即排名：接口不透出分数，避免向量库的距离语义泄漏到 Tool 层（§6.1 第 2 条）。
        """


def _as_many(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set, frozenset)) else [value]


def _matches_list_field(actual: list[str], expected: Any) -> bool:
    wanted = _as_many(expected)
    return any(item in actual for item in wanted)


def _matches_scope_field(actual: list[str], expected: Any) -> bool:
    """device_type 专用：交集命中，或该块声明全机型通用。"""
    if COMMON_SCOPE in actual and len(actual) == 1:
        return True
    return _matches_list_field(actual, expected)


def _matches(chunk: Chunk, filters: Mapping[str, Any] | None) -> bool:
    """把过滤条件逐个下推。空 filters 表示不过滤。"""
    if not filters:
        return True
    for key, expected in filters.items():
        if key == "device_type":
            if not _matches_scope_field(chunk.device_type, expected):
                return False
        elif key == "alarm_code":
            if not _matches_list_field(chunk.alarm_code, expected):
                return False
        elif key in {"source_file", "doc_title", "section"}:
            actual = getattr(chunk, key)
            if actual not in _as_many(expected):
                return False
        elif key == "synthetic":
            if chunk.synthetic is not bool(expected):
                return False
        else:  # 未知键由 search 在调用前统一拦掉；这里再兜一层，防止有人绕过入口直接用。
            raise ValueError(f"未知过滤键 {key!r}，可用键是 {sorted(FILTER_KEYS)}")
    return True


class InMemoryRetriever(Retriever):
    """全量载入进程内存、纯 Python 余弦的检索实现（1A 的唯一实现）。"""

    def __init__(self, chunks: Sequence[Chunk], vectors: Sequence[Sequence[float]], embedder: Embedder) -> None:
        if len(chunks) != len(vectors):
            raise ValueError(f"块数 {len(chunks)} 与向量数 {len(vectors)} 不一致，索引会错位")
        widths = {len(vector) for vector in vectors}
        if len(widths) > 1:
            raise ValueError(f"向量维度不齐：{sorted(widths)}")
        self._chunks = list(chunks)
        self._vectors = [list(vector) for vector in vectors]
        self._norms = [math.sqrt(sum(v * v for v in vector)) for vector in self._vectors]
        self._embedder = embedder

    @classmethod
    async def create(cls, chunks: Sequence[Chunk], embedder: Embedder) -> "InMemoryRetriever":
        """用 embedder 把块编码成向量并建索引。

        建索引要 await，所以走工厂方法而不是 `__init__`：构造器里不能 await，硬塞会把
        "先编码再用"变成调用方的口头义务。
        """
        vectors = await embedder.embed([chunk.text for chunk in chunks])
        return cls(chunks, vectors, embedder)

    @property
    def size(self) -> int:
        return len(self._chunks)

    async def search(
        self,
        query: str,
        top_k: int = 5,
        filters: Mapping[str, Any] | None = None,
    ) -> list[Chunk]:
        if top_k < 0:
            raise ValueError(f"top_k 不能为负，收到 {top_k}")
        self._check_filters(filters)
        if top_k == 0 or not self._chunks:
            return []
        (query_vector,) = await self._embedder.embed([query])
        return self.rank(query_vector, top_k=top_k, filters=filters)

    async def embed_queries(self, queries: Sequence[str]) -> list[list[float]]:
        """批量拿查询向量，供 `rank()` 复用。

        存在的理由是**成本与可比性**：评测要跑"过滤前 / 过滤后"两个 arm，若每个 arm 都调
        `search()`，同一个问题会被编码两次——API 请求翻倍，且两次编码若有任何抖动，对比
        就不是"只有 filters 不同"的单变量实验。批量编码一次、两个 arm 共用同一组向量，
        差值才只可能来自过滤本身。
        """
        return await self._embedder.embed(list(queries))

    def rank(
        self,
        query_vector: Sequence[float],
        *,
        top_k: int = 5,
        filters: Mapping[str, Any] | None = None,
    ) -> list[Chunk]:
        """向量版的排序；过滤与打分逻辑与 `search()` 完全共用，不另写一套。

        **刻意不放进 `Retriever` 抽象接口**：它暴露向量，属于实现细节，只给需要精确控制
        编码次数的评测器用。业务侧（Tool / Agent）一律走 `search()`——否则 §6.1 第 2 条
        "类型不外泄"就从向量这里漏走了。
        """
        if top_k < 0:
            raise ValueError(f"top_k 不能为负，收到 {top_k}")
        self._check_filters(filters)
        if top_k == 0 or not self._chunks:
            return []
        query_norm = math.sqrt(sum(value * value for value in query_vector))
        ranked: list[tuple[float, int, Chunk]] = []
        for index, chunk in enumerate(self._chunks):
            # 过滤先于打分：候选集先缩小，才谈得上"过滤是比语义相似度更硬的保证"（§5.3）。
            if not _matches(chunk, filters):
                continue
            ranked.append((self._similarity(query_vector, query_norm, index), index, chunk))
        # 分数相同时按 (source_file, section, 索引序) 兜底，保证次序可复现——评测跑两遍
        # 必须得到同样的召回顺序，否则两层判定的结果不可比。
        ranked.sort(key=lambda item: (-item[0], item[2].source_file, item[2].section, item[1]))
        return [chunk for _, _, chunk in ranked[:top_k]]

    @staticmethod
    def _check_filters(filters: Mapping[str, Any] | None) -> None:
        unknown = sorted(set(filters or {}) - FILTER_KEYS)
        if unknown:
            raise ValueError(
                f"filters 含未知键 {unknown}；可用键是 {sorted(FILTER_KEYS)}。"
                "静默忽略未知键会把拼错的过滤条件当成'没有过滤'，属于不可接受的假绿"
            )

    def _similarity(self, query_vector: Sequence[float], query_norm: float, index: int) -> float:
        """余弦相似度；任一侧模长为 0 时按"最不相干"记 0.0，不抛异常。

        真实 embedding 对空文本可能给出零向量，夹角在此无定义。让这类块排在最后比让整批
        检索失败好得多，所以这是有意为之，不是漏判。
        """
        document_norm = self._norms[index]
        if query_norm == 0.0 or document_norm == 0.0:
            return 0.0
        dot = sum(q * d for q, d in zip(query_vector, self._vectors[index], strict=True))
        return dot / (query_norm * document_norm)
