"""InMemoryRetriever 的契约守卫（Day 12 Step 1A）。

对应 docs/rag-design.md §6.1（可替换接口与三条约束）、§5.3（过滤检索是比语义相似度更硬
的保证）、§8.4 K-3（五类机型阈值逐字相同，跨机型区分**只剩**元数据过滤这一条路）。

四条不是随手定的规矩，记在这里：

1. **filters 必须真下推**。K-3 把跨机型区分全押在过滤上：语义相似度区分不了五份数值
   相同的规格表。所以实现只要"把 filters 收下但不用"，保证就消失了——而它看起来一切正常。
   为此本文件不只断言"过滤生效"，还断言**忽略 filters 的实现会被同一条断言抓住**
   （`test_忽略filters的实现必须被契约抓住`）。守卫要能失败，这是 Day 8/10 的变异测试惯例。
2. **未知过滤键报错，不静默忽略**。静默忽略等于把拼错的键当成"没有过滤条件"，是最难查的
   一种假绿。
3. **`common` 段落不参与机型排除**。告警码手册、决策树等四份是 `device_type: common`，
   它们对任何机型都相关。若按"机型必须等值"来过滤，按 compressor 检索会把《告警码手册》
   一起挡掉——那是真实的功能缺陷，不是测试选择。
4. **排序用余弦不是点积**（见 `test_排序按余弦而不是点积`），且分数相同时次序必须可复现。
"""

import ast
import dataclasses
import math
from collections.abc import Sequence
from pathlib import Path

import pytest

from app.rag.chunker import load_corpus
from app.rag.embedding import Embedder, StubEmbedder
from app.rag.retriever import InMemoryRetriever, Retriever
from app.rag.types import Chunk

RAG_PKG = Path(__file__).resolve().parents[1] / "app" / "rag"


def _chunk(
    section: str,
    device_type: Sequence[str],
    *,
    source_file: str = "S.md",
    doc_title: str = "测试手册",
    text: str = "正文",
    alarm_code: Sequence[str] = (),
) -> Chunk:
    return Chunk(
        text=text,
        source_file=source_file,
        doc_title=doc_title,
        section=section,
        device_type=list(device_type),
        alarm_code=list(alarm_code),
        synthetic=True,
    )


class _TableEmbedder(Embedder):
    """按字面量表返回向量的测试桩——余弦 vs 点积这类判别需要精确控制向量。"""

    def __init__(self, table: dict[str, list[float]]) -> None:
        self._table = table
        self._dimensions = len(next(iter(table.values())))

    @property
    def dimensions(self) -> int:
        return self._dimensions

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [list(self._table[t]) for t in texts]


def _assert_只含压缩机或通用段(chunks: Sequence[Chunk]) -> None:
    """契约断言本身，供正反两用：真实现必须通过，忽略 filters 的实现必须在这里红。"""
    offenders = [
        f"{c.source_file}:{c.section}={c.device_type}"
        for c in chunks
        if not (
            "compressor" in c.device_type
            or (len(c.device_type) == 1 and c.device_type[0] == "common")
        )
    ]
    assert not offenders, f"过滤器被忽略，混进其它机型的段落：{offenders}"


@pytest.fixture(scope="module")
async def corpus_retriever() -> Retriever:
    return await InMemoryRetriever.create(load_corpus().chunks, StubEmbedder(dimensions=64))


# ---------------------------------------------------------------- filters 真下推（验收硬条件）

async def test_按compressor过滤_不得召回电机段落(corpus_retriever: Retriever) -> None:
    """本文件的主验收项。

    五份机型手册 §2 的数字逐字相同（K-3），所以"排气温度阈值是多少"这类问题在语义上
    对压缩机/电机/水泵段落几乎同距——唯一能把电机挡在外面的是 device_type 过滤。
    """
    hits = await corpus_retriever.search(
        "额定温度范围是多少", top_k=len(load_corpus().chunks), filters={"device_type": "compressor"}
    )
    _assert_只含压缩机或通用段(hits)
    motor_spec = [
        c for c in hits if c.source_file == "A系列电机维修手册.md" and c.section.startswith("2.")
    ]
    assert motor_spec == [], "过滤没生效：电机的规格表被召回了"
    assert any(
        c.source_file == "A系列压缩机维修手册.md" and c.section.startswith("2.") for c in hits
    ), "过滤生效但压缩机自己的块也没进来——下推条件写反了"


async def test_查valve要能召回多值段落valve_sensor(corpus_retriever: Retriever) -> None:
    """§11.7.3 记的那个迁移坑在 1A 就被挡住：`valve,sensor` 不是字符串相等关系。

    如果实现写成 `c.device_type == "valve"` 或 `== ["valve"]`，这份手册的所有段落都会在
    按 valve 过滤时消失——而语料里根本没有 device_type == ["valve"] 的块，测试会一直"绿"
    到上线那天。
    """
    hits = await corpus_retriever.search(
        "内泄漏会不会触发告警码", top_k=len(load_corpus().chunks), filters={"device_type": "valve"}
    )
    assert hits, "按 valve 过滤一条都没有：多值匹配没实现"
    assert all(
        "valve" in c.device_type or (len(c.device_type) == 1 and c.device_type[0] == "common")
        for c in hits
    )
    multi = [c for c in hits if c.device_type == ["valve", "sensor"]]
    assert multi, "device_type 为 valve+sensor 双值的段落必须被 valve 查询召回（交集语义）"


async def test_common段落不被机型过滤排除(corpus_retriever: Retriever) -> None:
    """按 compressor 过滤时，《告警码手册》这类 common 文档必须仍然可见。

    否则"ALM-T001 的未恢复口径是什么"在带机型上下文的问题里会查不到答案——那是真实缺陷。
    """
    hits = await corpus_retriever.search(
        "未恢复的告警是不是说明问题仍然存在",
        top_k=len(load_corpus().chunks),
        filters={"device_type": "compressor"},
    )
    assert any(c.device_type == ["common"] for c in hits), "common 段落被机型过滤误挡"
    assert any(c.source_file == "告警码手册.md" for c in hits)


async def test_按alarm_code过滤是严格包含_不做通用放行(corpus_retriever: Retriever) -> None:
    """两个多值字段的匹配规则故意不同，这里把差异钉住：

    - `device_type` 里的 `common` 是一个**显式声明的适用范围**（"全机型通用"），所以按机型
      过滤时它必须放行；
    - `alarm_code` 为空只表示**这块没标注码**，不等于"适用所有码"。若照 device_type 那样
      把空值放行，按码过滤就形同虚设（语料里绝大多数块都没有码）。
    """
    hits = await corpus_retriever.search(
        "这个码怎么处理", top_k=len(load_corpus().chunks), filters={"alarm_code": "ALM-V001"}
    )
    assert hits, "按 ALM-V001 过滤一条都没有：码没派生进元数据，或匹配写成了等值比较"
    assert all("ALM-V001" in c.alarm_code for c in hits), "alarm_code 过滤出现了未标注该码的块"


async def test_未知过滤键报错而不是被静默忽略(corpus_retriever: Retriever) -> None:
    """拼错的键如果被当成"没有过滤条件"，结果会看起来正常、实际上放宽了召回。"""
    with pytest.raises(ValueError, match="device_type"):
        await corpus_retriever.search("任意", top_k=3, filters={"devicetype": "compressor"})
    with pytest.raises(ValueError):
        await corpus_retriever.search("任意", top_k=3, filters={"页码": 3})


async def test_空filters与None都不过滤(corpus_retriever: Retriever) -> None:
    full = await corpus_retriever.search("额定温度", top_k=48)
    assert len(full) == 48
    none_ = await corpus_retriever.search("额定温度", top_k=48, filters=None)
    empty = await corpus_retriever.search("额定温度", top_k=48, filters={})
    assert full == none_ == empty


async def test_过滤条件互相矛盾时返回空而不是抛异常(corpus_retriever: Retriever) -> None:
    hits = await corpus_retriever.search(
        "高温", top_k=10, filters={"device_type": "sensor", "source_file": "A系列电机维修手册.md"}
    )
    assert hits == []


# ---------------------------------------------------------------- 守卫必须能失败

async def test_忽略filters的实现必须被契约抓住() -> None:
    """这条不测产品，测的是"上面那批断言有没有牙齿"。

    若有人把 InMemoryRetriever 改成"收下 filters 但不使用"（现实中表现为把过滤挪到 prompt
    里"请只参考压缩机章节"），第 ① 组测试必须红。这里用一个故意的错误实现证明它确实红。
    """

    class IgnoreFiltersRetriever(Retriever):
        async def search(
            self,
            query: str,
            top_k: int = 5,
            filters: dict[str, object] | None = None,
        ) -> list[Chunk]:
            return [c for c in load_corpus().chunks if c.synthetic][:top_k]

    bad = IgnoreFiltersRetriever()
    hits = await bad.search("额定温度范围是多少", top_k=48, filters={"device_type": "compressor"})
    with pytest.raises(AssertionError):
        _assert_只含压缩机或通用段(hits)

    with pytest.raises(AssertionError):
        _assert_只含压缩机或通用段([_chunk("2. 规格", ["motor"])])
    _assert_只含压缩机或通用段([_chunk("2. 规格", ["compressor"]), _chunk("1. 码表", ["common"])])


# ---------------------------------------------------------------- 相似度与排序

async def test_排序按余弦而不是点积() -> None:
    """点积会偏向模长大的向量：A=[10,0] 与 query=[1,1] 点积 10 大于 B=[1,0.5] 的 1.5，
    但余弦上 A≈0.707 低于 B≈0.949。用点积实现时这条断言会红。"""
    chunks = [_chunk("A 节", ["compressor"], text="a"), _chunk("B 节", ["compressor"], text="b")]
    embedder = _TableEmbedder(
        {"a": [10.0, 0.0], "b": [1.0, 0.5], "q": [1.0, 1.0]}
    )
    retriever = await InMemoryRetriever.create(chunks, embedder)
    hits = await retriever.search("q", top_k=2)
    assert [c.section for c in hits] == ["B 节", "A 节"], "结果按点积排了序，没做模长归一"


async def test_分数全同的块次序稳定可复现() -> None:
    """并列时必须有个确定的兜底次序，否则同一次评测跑两遍结果不同，Day 10 那套两层判定
    就失去可复现性。"""
    chunks = [
        _chunk("9. 乙", ["compressor"], source_file="Z.md", text="same"),
        _chunk("1. 甲", ["compressor"], source_file="A.md", text="same"),
        _chunk("5. 中", ["compressor"], source_file="A.md", text="same"),
    ]
    embedder = _TableEmbedder({"same": [1.0, 0.0], "q": [1.0, 0.0]})
    retriever = await InMemoryRetriever.create(chunks, embedder)
    first = await retriever.search("q", top_k=3)
    second = await retriever.search("q", top_k=3)
    assert [c.source_file for c in first] == ["A.md", "A.md", "Z.md"]
    assert [c.section for c in first] == ["1. 甲", "5. 中", "9. 乙"], "并列块次序依赖插入顺序或哈希"
    assert first == second


async def test_全零向量的块排在最后而不是让检索崩掉() -> None:
    """余弦在零向量上无定义（分母为 0）。真实 embedding 对空文本可能返回零向量，
    这里必须在接口层就定好行为：当作最不相干，不得抛异常。"""
    chunks = [_chunk("零块", ["compressor"], text="zero"), _chunk("有块", ["compressor"], text="one")]
    norm = math.sqrt(2)
    embedder = _TableEmbedder({"zero": [0.0, 0.0], "one": [1.0 / norm, 1.0 / norm], "q": [1.0, 1.0]})
    retriever = await InMemoryRetriever.create(chunks, embedder)
    hits = await retriever.search("q", top_k=2)
    assert [c.section for c in hits] == ["有块", "零块"]


async def test_完全相同的文本排在最前() -> None:
    """桩向量是内容哈希，语义没有意义；唯一可依赖的关系是"同一文本余弦为 1"。
    1A 用它验证 query→索引→排序这条链路是通的，语义质量留给 1B 的真 embedding。"""
    chunks = [_chunk("甲", ["compressor"], text="排气温度告警处置"), _chunk("乙", ["compressor"], text="保养周期")]
    retriever = await InMemoryRetriever.create(chunks, StubEmbedder(dimensions=32))
    hits = await retriever.search("排气温度告警处置", top_k=2)
    assert hits[0].section == "甲"


# ---------------------------------------------------------------- top_k 与空索引边界

async def test_top_k_生效且不越界(corpus_retriever: Retriever) -> None:
    assert len(await corpus_retriever.search("高温", top_k=3)) == 3
    assert len(await corpus_retriever.search("高温", top_k=999)) == 48, "top_k 超过候选数应返回全部"


async def test_top_k_为零返回空列表(corpus_retriever: Retriever) -> None:
    assert await corpus_retriever.search("高温", top_k=0) == []


async def test_负_top_k_报错(corpus_retriever: Retriever) -> None:
    with pytest.raises(ValueError):
        await corpus_retriever.search("高温", top_k=-1)


async def test_空语料库检索返回空而不是抛异常() -> None:
    retriever = await InMemoryRetriever.create([], StubEmbedder(dimensions=8))
    assert await retriever.search("任何", top_k=5) == []
    assert await retriever.search("任何", top_k=5, filters={"device_type": "compressor"}) == []


async def test_接口不能被直接实例化且必须实现search() -> None:
    with pytest.raises(TypeError):
        Retriever()  # type: ignore[abstract]

    class NoSearch(Retriever):
        pass

    with pytest.raises(TypeError):
        NoSearch()  # type: ignore[abstract]


# ---------------------------------------------------------------- rank / embed_queries
# 这两个入口只为评测的"单变量对比"而存在（见方法文档字符串），所以必须钉住：
# 它们与 search() 走的是同一套过滤与打分，不是第二套实现。

async def test_rank_与_search_结果必须逐条相同(corpus_retriever: Retriever) -> None:
    assert isinstance(corpus_retriever, InMemoryRetriever)
    for filters in (None, {"device_type": "compressor"}, {"alarm_code": "ALM-V001"}):
        vector = (await corpus_retriever.embed_queries(["排气温度告警怎么处置"]))[0]
        by_rank = corpus_retriever.rank(vector, top_k=8, filters=filters)
        by_search = await corpus_retriever.search("排气温度告警怎么处置", top_k=8, filters=filters)
        assert [(c.source_file, c.section) for c in by_rank] == [
            (c.source_file, c.section) for c in by_search
        ], f"rank 与 search 分叉了（filters={filters}）——两处各写一套排序就是下一次 bug 的来源"


async def test_rank_同样拒绝未知过滤键(corpus_retriever: Retriever) -> None:
    vector = (await corpus_retriever.embed_queries(["任意"]))[0]
    with pytest.raises(ValueError, match="未知键"):
        corpus_retriever.rank(vector, top_k=3, filters={"devicetype": "compressor"})


async def test_批量编码与逐条编码必须一致(corpus_retriever: Retriever) -> None:
    """两个 arm 共用一批向量这件事的前提，就是批量与逐条给出同一组数。"""
    assert isinstance(corpus_retriever, InMemoryRetriever)
    batch = await corpus_retriever.embed_queries(["高温", "振动"])
    one_by_one = [
        await corpus_retriever.embed_queries(["高温"]),
        await corpus_retriever.embed_queries(["振动"]),
    ]
    assert batch[0] == one_by_one[0][0]
    assert batch[1] == one_by_one[1][0]


# ---------------------------------------------------------------- Chunk 与分层守卫

def test_chunk_是frozen但list字段仍可就地修改_所以不做hashable() -> None:
    chunk = _chunk("2. 规格", ["compressor"])
    with pytest.raises(dataclasses.FrozenInstanceError):
        chunk.section = "改了"  # type: ignore[misc]
    chunk.device_type.append("sensor")
    assert chunk.device_type == ["compressor", "sensor"]
    with pytest.raises(TypeError):
        hash(chunk)


_BANNED_ROOTS = frozenset(
    {
        "sqlalchemy",
        "app.services",
        "app.repositories",
        "app.models",
        "app.api",
        "app.agent",
        "app.tools",
        "app.core",
    }
)
_NETWORK_ROOTS = frozenset({"openai", "httpx", "httpx2"})
# §12.5 决定四的白名单：只有这一个文件允许碰网络 SDK。
NETWORK_ALLOWLIST = {"embedding.py": _NETWORK_ROOTS}


def _scan_offenders(pkg_dir: Path) -> list[str]:
    """扫一个目录里的 py 文件，返回"不该出现的导入"清单。

    抽成函数而不是写在断言里，是为了能拿**合成文件**去验它有没有牙：直接改仓库里的源文件
    做变异会污染工作区（1A 那轮我已经吃过一次"变异脚本被权限拦下"的教训），而用 tmp_path
    造两个假模块既能证明放行分支生效，也能证明越权分支会红。
    """
    offenders: list[str] = []
    for path in sorted(pkg_dir.glob("*.py")):
        allowed = NETWORK_ALLOWLIST.get(path.name, frozenset())
        banned = _BANNED_ROOTS | (_NETWORK_ROOTS - allowed)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            else:
                continue
            for name in names:
                roots = {name, ".".join(name.split(".")[:2])}
                if roots & banned:
                    offenders.append(f"{path.name}:{name}")
    return offenders


def test_rag_包不得依赖业务层_网络层只允许_embedding_py_agents_md_47() -> None:
    """RAG 独立于业务 Service（AGENTS.md §4.7），网络依赖按 §12.5 决定四收成白名单。

    **这条守卫不许整条删**：1A 时它是"全禁网络"，1B 变成"只放 embedding.py 一个文件"。
    放宽一处并写清为什么，比拆掉整条更可审计——删掉它等于把分层边界从可执行断言降级成
    口头约定。新增文件若需要网络依赖，要改的是这张表。
    """
    assert _scan_offenders(RAG_PKG) == []


def test_白名单只放行_embedding_py_别的文件引网络依赖必须被抓(tmp_path: Path) -> None:
    """证明白名单不是"看着像有保护"：embedding.py 引 openai 通过，retriever.py 引就报错。"""
    (tmp_path / "embedding.py").write_text("from openai import OpenAI\n", encoding="utf-8")
    (tmp_path / "chunker.py").write_text("import yaml\n", encoding="utf-8")
    assert _scan_offenders(tmp_path) == []

    (tmp_path / "retriever.py").write_text("import httpx2\n", encoding="utf-8")
    assert _scan_offenders(tmp_path) == ["retriever.py:httpx2"]


def test_业务层依赖在任何模块都不许出现_含_embedding_py(tmp_path: Path) -> None:
    """白名单只放宽网络 SDK，**不放宽业务层**：embedding.py 引 app.core 也必须被抓。

    这条是把"配置由调用方注入"变成可执行约束的地方（§12.5 决定四的 app.core 禁令）。
    """
    (tmp_path / "embedding.py").write_text(
        "import openai\nfrom app.core.config import get_settings\n", encoding="utf-8"
    )
    assert _scan_offenders(tmp_path) == ["embedding.py:app.core.config"]
