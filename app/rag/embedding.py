"""嵌入层接口 + 离线桩（Day 12 Step 1A，零真机）。

`Embedder` 是 §6.1 那条"可替换"纪律在嵌入侧的落点：`InMemoryRetriever` 与将来的
`MilvusRetriever` 都只认这个接口，1B 接智谱 `embedding-3` 时换的是装配点，不是调用方。

**`StubEmbedder` 用 `hashlib`，不是内置 `hash()`——这条不要"优化"**：CPython 对 `str` 的
`hash()` 带每进程随机盐（`PYTHONHASHSEED`），它在单个进程内完全稳定，所以"同实例两次相等"
"新建实例相等"这类测试全都会绿，只有跨进程才暴露。桩向量一旦不可跨进程复现，基于它的检索
测试结果就成了每次运行都不同的东西，而全量 pytest 仍然全绿——这与 Day 10 给 T2 定的
`zero_discrimination` 是同一类问题：判据本身失去区分度。守卫写在
`tests/test_rag_embedding.py` 的文件头与跨进程那条测试里，比只写在这行注释里更难被绕过。

桩向量**没有语义**：它是内容的伪随机指纹，所以"排气温度"和"泵体温度"不会因为意思相近而靠近。
1A 因此只测链路（过滤、下推、top_k、确定性、归一化），语义质量留给 1B 用真 embedding 验。
"""

import asyncio
import hashlib
import math
from abc import ABC, abstractmethod
from collections.abc import Sequence

# 桩向量的默认维度。与真实模型无关，纯粹是"够小、够快、够撞不出巧合"。
DEFAULT_DIMENSIONS = 64


class Embedder(ABC):
    """文本 → 向量的抽象接口。

    刻意做成 async：1B 要走真 HTTP，而调用方（Tool → Service 之外的检索路径）本来就都在
    事件循环里。桩实现立刻返回，不因此增加开销；反过来先做成同步再改 async，会连带改所有
    调用点与测试，那才是真的贵。
    """

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """向量长度。检索层用它校验索引与查询是否同一模型。"""

    @abstractmethod
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        """按输入顺序返回向量。

        顺序契约是硬的：索引侧与查询侧靠位置对应文本，错位一次就会把所有段落配到错误的向量上，
        而且几乎不会报错。
        """


class StubEmbedder(Embedder):
    """确定性伪随机向量：同一文本永远得到同一个单位向量。

    构造方式：把 `(计数器, 文本)` 送进 `hashlib.sha256`，反复取摘要填满所需维度，值域
    映射到 [-1, 1)，最后做 L2 归一化。归一化后余弦与点积等价，但检索层仍然按余弦实现
    （见 `app/rag/retriever.py`）——真实 embedding 不保证单位模长。
    """

    def __init__(self, *, dimensions: int = DEFAULT_DIMENSIONS) -> None:
        if dimensions <= 0:
            raise ValueError(f"dimensions 必须是正整数，收到 {dimensions}")
        self._dimensions = dimensions

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def _vector(self, text: str) -> list[float]:
        encoded = text.encode("utf-8")
        raw: list[float] = []
        counter = 0
        while len(raw) < self._dimensions:
            # 长度前缀把"计数器 + 文本"的分界固定住，避免不同 (counter, text) 组合
            # 拼出同一个字节串而撞到相同向量。
            digest = hashlib.sha256(counter.to_bytes(4, "big") + encoded).digest()
            raw.extend(byte / 127.5 - 1.0 for byte in digest)
            counter += 1
        values = raw[: self._dimensions]
        # 值为 0 当且仅当摘要字节恰为 127；要整段维度全为 0 需要全部字节全等于 127，
        # 对 sha256 不可达，所以这里不为 norm==0 设防御分支（设了反而给出未归一化的向量，
        # 违背本类的归一化契约）。
        norm = math.sqrt(sum(value * value for value in values))
        return [value / norm for value in values]


# 智谱 OpenAI 兼容端点单次请求的数组上限（文档口径，未实测；超限会 400）。
# 分批不是防御性冗余，而是"48 块一次全塞"这种写法在语料一过 64 块就会当场失败。
# 一次请求能带多少条文本。Day 12 1C 起做成公开常量：调用方要算"这次评测真打了多少个
# API 请求"就必须知道分批大小（docs/rag-design.md §14.6 F-3），留着下划线等于让调用方猜，
# 而猜错的口径会一路报到结果里去。
MAX_BATCH = 64


class EmbeddingConfigError(RuntimeError):
    """嵌入配置不可用。消息只说明缺了哪一项，不含密钥、base_url 或任何连接信息。"""


class ZhipuEmbedder(Embedder):
    """智谱 embedding-3（OpenAI 兼容端点）。1B 的真模型实现。

    两条不是随手写的约束：

    1. **配置全部由调用方注入**，本类不 import `app.core.config`。这是 §12.5 决定四那张
       白名单表里 `app.core` 禁令的直接后果，也正是"组合根显式装配"那条纪律（
       docs/http-endpoint-design.md §0/§4）在 RAG 侧的延续——好处是 `app/rag` 整体仍可
       脱离环境变量与配置层单测，代价是装配代码要显式读一次 settings。
    2. **fail-closed 与 `get_llm()` 同构**：空 key、空 base_url 一律当场拒。空 base_url
       尤其危险——openai SDK 会回落到 `https://api.openai.com/v1`，等于把智谱的 key 静默
       发给另一家厂商（[app/core/llm.py:37-41] 那段注释记过同一个坑）。
    """

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        dimensions: int,
        connect_timeout_s: float = 5.0,
        read_timeout_s: float = 60.0,
        max_retries: int = 1,
    ) -> None:
        if not api_key:
            raise EmbeddingConfigError("嵌入未配置：缺少 API Key")
        if not base_url.strip():
            raise EmbeddingConfigError("嵌入未配置：base_url 为空（否则会静默回落到 api.openai.com）")
        if dimensions <= 0:
            raise EmbeddingConfigError(f"嵌入维度必须是正整数，收到 {dimensions}")
        self._model = model
        self._dimensions = dimensions
        # 客户端构造是纯本地动作，这里不联网；SDK 缺失也等到真正 embed 时才报。
        self._client = _build_client(
            api_key=api_key,
            base_url=base_url,
            connect_timeout_s=connect_timeout_s,
            read_timeout_s=read_timeout_s,
            max_retries=max_retries,
        )

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        out: list[list[float]] = []
        for start in range(0, len(texts), MAX_BATCH):
            batch = list(texts[start : start + MAX_BATCH])
            out.extend(await asyncio.to_thread(self._embed_batch, batch))
        return out

    def _embed_batch(self, batch: list[str]) -> list[list[float]]:
        response = self._client.embeddings.create(model=self._model, input=batch, dimensions=self._dimensions)
        items = sorted(response.data, key=lambda item: item.index)
        # 顺序契约：SDK 的 data 带 index，正常应已按输入排好；显式按 index 复位是因为
        # 索引侧与查询侧靠位置对应文本，错一位就会把所有段落配到错误的向量上且不报错。
        if len(items) != len(batch):
            raise EmbeddingConfigError(f"嵌入返回 {len(items)} 条，请求 {len(batch)} 条，数量不符")
        vectors = [list(item.embedding) for item in items]
        wrong = [len(vector) for vector in vectors if len(vector) != self._dimensions]
        if wrong:
            # 维度不符必须硬失败：混进不同维度的向量之后，余弦仍然可算、结果仍然可看，
            # 只有质量悄悄坏掉，是最难归因的一类错误（§11.2 表末行同一条纪律）。
            raise EmbeddingConfigError(f"嵌入维度不符：期望 {self._dimensions}，收到 {sorted(set(wrong))}")
        return vectors


def _build_client(
    *,
    api_key: str,
    base_url: str,
    connect_timeout_s: float,
    read_timeout_s: float,
    max_retries: int,
) -> object:
    """构造 OpenAI 兼容客户端。延迟导入，SDK 不在时本模块仍可被 import。"""
    try:
        from httpx2 import Timeout
        from openai import OpenAI
    except ImportError as exc:  # pragma: no cover - 取决于环境里装了哪些包
        raise EmbeddingConfigError("嵌入 SDK 未安装：openai / httpx2") from exc
    return OpenAI(
        api_key=api_key,
        base_url=base_url,
        timeout=Timeout(
            connect=connect_timeout_s,
            read=read_timeout_s,
            write=read_timeout_s,
            pool=read_timeout_s,
        ),
        max_retries=max_retries,
    )
