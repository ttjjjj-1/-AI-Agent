"""RAG 层 1 检索命中率评测（Day 12 Step 1B）：**真调智谱 embedding-3**，默认不进 pytest。

怎么跑（必须在仓库根目录，因为要 import app 包）：

    # 先离线跑一遍 plumbing（不联网、不花钱，验解析与 CSV 本身没坏）
    D:/anaconda3/envs/agentops/python.exe -m evals.rag_retrieval --stub

    # 真机：全 59 条
    D:/anaconda3/envs/agentops/python.exe -m evals.rag_retrieval

    # 少量试跑（先看解析对不对，再决定要不要全量）
    D:/anaconda3/envs/agentops/python.exe -m evals.rag_retrieval --limit 8 --verbose

三处**读结果前必看**的诚实声明：

1. **这是 baseline，不是结论**（§7.2）。它只回答"当前语料 + 当前切块 + 当前 embedding +
   这几个 top_k 下，召回够不够"，不回答"RAG 做得好不好"。
2. **必须分文档看，不能只看总数**。前 29 条几乎全围绕压缩机手册、题面与语料措辞高度重合；
   后 30 条多数要跨文档或走独有判据。混在一起报一个总数，会用容易题掩盖难题。
3. **`--stub` 那次运行不是可有可无的**：它用**没有任何语义**的桩向量跑同一个判定器。
   如果桩也能拿到很高的命中率，那说明这个指标本身没有区分度（Day 10 给 T2 定的
   `zero_discrimination` 同一类错误），此时真机的数字也不能信。两条曲线之间的差距才是
   "embedding 有贡献"的证据。

**两个口径的名字按语义定，不合并（§12.7 的裁定）**：

| 口径 | 含义 | 什么条件下才可能达到 |
|---|---|---|
| **节级 section-level** | `source_file` 命中期望文档，**且**块的 `section` 以期望节号开头 | **需要 C 案切块**（三级小节独立成块 + 父标题回填）才能真实改善；A 案下它测的是"切块粒度的符合度"，不是检索质量 |
| **块级 chunk-level** | 文档命中，且该 `##` 块内含期望的三级小节（`### 4.2` 在块文本里） | **A 案切块下的实际效果**，即当前系统真正能给到用户的召回可用性 |

**引用这两个数字时必须一起带上这句：块级命中率是当前真实可用性；节级命中率的差额是
"C 案切块值不值得做"的度量，不是"检索质量差多少"。**合并成一个数就失去了这个区分度——
这正是发起裁定不合并的理由（§12.7）。

第三个维度是**过滤对比**：同一批查询向量、同一批块向量，只改 `filters`，比较块级命中率。
这是 §9 第 4 项"`device_type` 过滤是必需项"的第一手证据（K-3：阈值五类相同，语义分不开，
只剩过滤）。两个 arm 共用向量是刻意的——分别调 `search()` 会把同一问题编码两次，请求翻倍，
且一旦编码有任何抖动，对比就不再是单变量实验（见 `InMemoryRetriever.embed_queries` 文档）。
"""

import argparse
import asyncio
import csv
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from app.core.config import get_settings
from app.rag.chunker import ChunkResult, load_corpus
from app.rag.embedding import Embedder, StubEmbedder, ZhipuEmbedder
from app.rag.retriever import InMemoryRetriever
from app.rag.types import Chunk

# 期望解析与答案 token 抽取的唯一口径在检查器里，两处不许各写一套。
from app.rag.retriever import COMMON_SCOPE
from evals.check_qa_expectations import answer_tokens, resolve_expected

REPO_ROOT = Path(__file__).resolve().parents[1]
QA_PATH = REPO_ROOT / "data" / "knowledge" / "qa-pairs.yaml"
RESULTS_DIR = REPO_ROOT / "evals" / "results"

TOP_KS = (1, 3, 5, 10)

def _hit(ranked: list[Chunk], expected: list[tuple[str, str | None]], *, lenient: bool, k: int) -> bool:
    """top-k 前缀里是否存在满足某个 (文档, 节号) 期望的块。"""
    window = ranked[:k]
    for file, section in expected:
        for chunk in window:
            if chunk.source_file != file:
                continue
            if section is None:
                return True
            if chunk.section.startswith(f"{section}.") or chunk.section.startswith(f"{section} "):
                return True
            if lenient and f"### {section} " in chunk.text:
                return True
    return False


def _recalled_doc_can_answer(expected_answer: str, window: list[Chunk]) -> bool:
    """召回窗口里是否有一份文档**也含该题的答案关键 token**。

    与检查器共用同一个 `answer_tokens`。题面期望写窄时，检索把"另一份也能答"的文档排上来是
    正常行为，判成 doc-miss 会把评测集的问题误算成检索失败。
    """
    # 强口径：只有码 / 型号 / 设备编号 / 带单位数值 / 独有专名才算"这份也能答"。
    tokens = answer_tokens(expected_answer, strong_only=True)
    if not tokens:
        return False
    return any(any(token in chunk.text for token in tokens) for chunk in window)


def _group_of(expected: list[tuple[str, str | None]]) -> str:
    if not expected:
        return "n/a"
    first = expected[0][0]
    return {
        "A系列压缩机维修手册.md": "压缩机手册",
        "A系列电机维修手册.md": "电机手册",
        "A系列水泵维修手册.md": "水泵手册",
        "A系列阀门与传感器维护手册.md": "阀门与传感器",
        "告警码手册.md": "告警码手册",
        "日常巡检与保养SOP.md": "巡检SOP",
        "故障诊断决策树.md": "决策树",
        "高温应急处置SOP.md": "高温应急SOP",
    }.get(first, first)


CSV_COLUMNS = [
    "index",
    "question",
    "batch",  # first29 / new30：题面难度的来源分界，报告按它单列
    "group",
    "expected_docs",
    "expected_sections",
    "smoke",  # 消费者：§7.2"前三条是最易档不许混算"——--limit 跑的条目靠它标出来
    "hit_section_k1",
    "hit_section_k3",
    "hit_section_k5",
    "hit_section_k10",
    "hit_chunk_k1",
    "hit_chunk_k3",
    "hit_chunk_k5",
    "hit_chunk_k10",
    # 归因列（不是命中率的另一种写法）：doc_present=0 是"没送到"，doc_present=1 而节级=0
    # 是"送到了但落在别的节"。两者下一步动作完全不同。
    "doc_present_k5",
    "cause",
    # 过滤对比两列：同一批向量、只改 filters，看块级命中率的差。
    # 消费者：§9 第 4 项"`device_type` 过滤是必需项"的证据表；inferred_filter 为空的条目
    # 不进这张表（题面没给机型线索就不该硬造过滤条件，造了就是拿答案当查询条件）。
    "inferred_filter",
    "chunk_k5_filtered",
    # 干扰块计数：top-5 里有多少块**不属于**推断出的机型（common 通用段不计入干扰）。
    # 加这两列是因为只看"目标文档在不在 top-5"会出现天花板效应：块级口径下过滤前后都是
    # 96.2%，既不能证明也不能否证过滤的价值。真正该量的是"过滤替用户清掉了多少干扰机型块"。
    "off_type_k5_nofilter",
    "off_type_k5_filtered",
    "top_doc",  # 消费者：人工核对"到底召回了什么"
    "top_section",
    "note",
]

# cause 的四个取值，对应四种不同的下一步动作——混成一个"失败"就没法决策。
CAUSE_HIT = "hit"  # 节级口径命中
CAUSE_DOC_MISS = "doc-miss"  # 期望文档完全没进 top-5：查 filters / 语料是否真有该内容 / 嵌入语义
CAUSE_SECTION_OTHER = "section-other"  # 文档进了但节不对：题面与目标节措辞不符，或排序问题
CAUSE_CHUNK_SHAPE = "chunk-shape"
# 第 5 类是 1B 之后补的：期望文档没进 top-5，**但召回上来的文档同样能回答这题**（含答案关键
# token）。那不是检索失败，而是 `expected_source` 写窄了——1B 的 [5][6][9][16][18] 全是这一类。
# 与真正的 doc-miss 分开，才能一眼看出"低命中里有多少是评测集自己的问题"。
CAUSE_JUDGE_NARROW = "judge-narrow"  # 期望过窄：召回的文档其实也能答


_TYPE_WORDS = {
    "压缩机": "compressor",
    "电机": "motor",
    "水泵": "pump",
    "阀门": "valve",
    "传感器": "sensor",
}
_CODE_IN_QUESTION = re.compile(r"A-(\d{3})")


def build_code_type_map(corpus: ChunkResult) -> dict[str, str]:
    """设备编号 → 机型，取自各手册 §1 的编号列举。

    生产上这一步等价于"查设备档案拿 type"（决策树 §2 里 `get_device_profile` 就是干这个的），
    所以不算把答案喂给查询。**但它确实来自同一批语料**，因此这条 arm 的证据强度要打折：
    它证明的是"过滤能挡住跨机型串味"，不证明"系统自己认得出机型"。
    """
    mapping: dict[str, str] = {}
    for chunk in corpus.chunks:
        if not chunk.section.startswith("1."):
            continue
        for code in re.findall(r"`(A-\d{3})`", chunk.text):
            for device_type in chunk.device_type:
                mapping.setdefault(code, device_type)
    return mapping


def infer_filter(question: str, code_types: dict[str, str]) -> str | None:
    """只从**题面**推 device_type；推不出就返回 None（不猜、不借 expected_source）。

    拿期望文档反推过滤条件会让这一 arm 变成自我实现——所以宁可缩小样本。
    """
    codes = _CODE_IN_QUESTION.findall(question)
    types = {code_types.get(f"A-{code}") for code in codes if code_types.get(f"A-{code}")}
    for word, device_type in _TYPE_WORDS.items():
        if word in question:
            types.add(device_type)
    return next(iter(types)) if len(types) == 1 else None


def _off_type_count(window: list[Chunk], device_type: str | None) -> str:
    """top-k 窗口里不属于该机型的块数（`common` 通用段不算干扰）。"""
    if not device_type:
        return ""
    return str(
        sum(
            1
            for chunk in window
            if device_type not in chunk.device_type and chunk.device_type != [COMMON_SCOPE]
        )
    )


def _hit_section(ranked, expected, k):  # 节级：需要 C 案切块才可能普遍达到
    return _hit(ranked, expected, lenient=False, k=k)


def _hit_chunk(ranked, expected, k):  # 块级：A 案切块下的实际可用性
    return _hit(ranked, expected, lenient=True, k=k)


async def evaluate(
    embedder: Embedder,
    corpus: ChunkResult,
    pairs: list[dict[str, str]],
    *,
    verbose: bool,
    smoke: bool = False,
) -> list[dict[str, Any]]:
    retriever = await InMemoryRetriever.create(corpus.chunks, embedder)
    code_types = build_code_type_map(corpus)
    # 一次性批量编码所有查询（≤64 条/请求由 ZhipuEmbedder 内部分批保证），两个 arm 共用同一组
    # 向量：这样"过滤前 / 过滤后"的差值只可能来自过滤，不来自编码抖动，也不翻倍花请求数。
    vectors = await retriever.embed_queries([pair["question"] for pair in pairs])
    rows: list[dict[str, Any]] = []
    for index, (pair, vector) in enumerate(zip(pairs, vectors, strict=True), start=1):
        query = pair["question"]
        ranked = retriever.rank(vector, top_k=max(TOP_KS))
        device_type = infer_filter(query, code_types)
        filtered = (
            retriever.rank(vector, top_k=max(TOP_KS), filters={"device_type": device_type})
            if device_type
            else []
        )
        expected, kind = resolve_expected(pair["expected_source"])
        window = ranked[:5]
        docs = {file for file, _ in expected}
        doc_present = int(any(chunk.source_file in docs for chunk in window))
        section5 = _hit_section(ranked, expected, 5)
        chunk5 = _hit_chunk(ranked, expected, 5)
        if kind in {"negative", "unresolved"}:
            cause = kind
        elif section5:
            cause = CAUSE_HIT
        elif chunk5:
            cause = CAUSE_CHUNK_SHAPE
        elif doc_present:
            cause = CAUSE_SECTION_OTHER
        elif _recalled_doc_can_answer(pair["expected_answer"], window):
            cause = CAUSE_JUDGE_NARROW
        else:
            cause = CAUSE_DOC_MISS
        row: dict[str, Any] = {
            "index": index,
            "question": query,
            "batch": "first29" if index <= 29 else "new30",
            "group": ("negative" if kind == "negative" else "unresolved" if kind == "unresolved" else _group_of(expected)),
            "expected_docs": "|".join(sorted(docs)),
            "expected_sections": "|".join(sorted({section for _, section in expected if section})),
            "smoke": "smoke" if smoke else "",
            "top_doc": window[0].source_file if window else "",
            "top_section": window[0].section if window else "",
            "note": kind,
            "doc_present_k5": "" if kind in {"negative", "unresolved"} else doc_present,
            "cause": cause,
            "inferred_filter": device_type or "",
            "off_type_k5_nofilter": _off_type_count(window, device_type),
            "off_type_k5_filtered": _off_type_count(filtered[:5], device_type),
            "chunk_k5_filtered": (
                "" if kind in {"negative", "unresolved"} or not device_type
                else int(_hit_chunk(filtered, expected, 5))
            ),
        }
        for k in TOP_KS:
            row[f"hit_section_k{k}"] = "" if kind in {"negative", "unresolved"} else int(_hit_section(ranked, expected, k))
            row[f"hit_chunk_k{k}"] = "" if kind in {"negative", "unresolved"} else int(_hit_chunk(ranked, expected, k))
        if verbose:
            print(
                f"[{index:2}] {query}\n     期望={row['expected_docs'] or '—'} §{row['expected_sections'] or '—'}"
                f"  cause={cause}  文档在场={row['doc_present_k5']}  过滤={row['inferred_filter'] or '—'}"
            )
            for chunk in ranked[:3]:
                print(f"     top: {chunk.source_file} §{chunk.section}")
        rows.append(row)
    return rows


def _rate(rows: list[dict[str, Any]], column: str, subset: list[dict[str, Any]]) -> str:
    scored = [row for row in subset if row[column] != ""]
    if not scored:
        return "n/a"
    hits = sum(int(row[column]) for row in scored)
    return f"{hits}/{len(scored)} = {hits / len(scored):.1%}"


def report(rows: list[dict[str, Any]], *, title: str) -> None:
    print(f"\n=== {title}：层 1 检索命中率 ===")
    print(
        "口径：**块级 chunk** = 文档命中且该 ## 块内含期望的三级小节 —— A 案切块下的**真实可用性**；\n"
        "      **节级 section** = 还要求块的 section 正好是期望节号 —— 差额**只能由 C 案切块改善**，\n"
        "      不是'检索质量差多少'。两个数不许合并、不许只引用其中一个（§12.7 的裁定）。"
    )
    scored = [row for row in rows if row["note"] == "positive"]
    print(f"计入分母 {len(scored)} 条；不计入：反例 "
          f"{sum(1 for r in rows if r['note'] == 'negative')} 条（正确答案是库里没有）、"
          f"解析不出 {sum(1 for r in rows if r['note'] == 'unresolved')} 条")
    print("\n按批次：")
    for label, subset in (
        ("全部", rows),
        ("前 29 条（压缩机为主，题面与语料措辞重合度高）", [r for r in rows if r["batch"] == "first29"]),
        ("后 30 条（跨文档与独有判据）", [r for r in rows if r["batch"] == "new30"]),
    ):
        print(f"  {label}")
        for k in TOP_KS:
            print(
                f"    k={k:<3} 块级 {_rate(rows, f'hit_chunk_k{k}', subset):<18}"
                f" 节级 {_rate(rows, f'hit_section_k{k}', subset)}"
            )
    print("\n按期望文档（每行给块级与节级两列，k=5）：")
    groups = sorted({row["group"] for row in rows})
    for group in groups:
        subset = [row for row in rows if row["group"] == group]
        print(
            f"  {group:<22} n={len(subset):<3}"
            f" 块级 {_rate(rows, 'hit_chunk_k5', subset):<18}"
            f" 节级 {_rate(rows, 'hit_section_k5', subset)}"
        )
    unresolved = [row for row in rows if row["note"] == "unresolved"]
    if unresolved:
        print("\n解析不出期望文档的条目（判据可信度问题，不算检索失败）：")
        for row in unresolved:
            print(f"  [{row['index']}] {row['question']}")

    # 归因表：命中率只说"低不低"，这张表说"低在哪一层"，两者的下一步动作完全不同。
    print("\n归因（以节级 k=5 为准；块级命中而节级未命中单列一类）：")
    causes = (
        (CAUSE_HIT, "命中", "无需动作"),
        (CAUSE_CHUNK_SHAPE, "块级命中而节级未命中", "切块粒度：三级小节按 A 案不独立成块 → 这是\"C 案值不值得做\"的度量，与 embedding 无关"),
        (CAUSE_SECTION_OTHER, "文档在场但节不对", "送到了没用：召回排序或题面与目标节措辞不符；先看 top_section"),
        (CAUSE_JUDGE_NARROW, "召回的文档也能答", "评测集问题：expected_source 写窄了，扩成多来源即可，不动检索"),
        (CAUSE_DOC_MISS, "期望文档没进 top-5", "真·没送到：查 filters 是否过严、语料里是否真有该内容，最后才怀疑嵌入语义"),
    )
    for cause, label, action in causes:
        subset = [row for row in rows if row["cause"] == cause]
        first = sum(1 for row in subset if row["batch"] == "first29")
        new = len(subset) - first
        print(f"  {label:<18} {len(subset):>3} 条（前 29 批 {first} / 后 30 批 {new}）→ {action}")
        if cause != CAUSE_HIT and subset:
            print("      条目：" + ", ".join(f"[{row['index']}]{row['top_doc'][:6]}" for row in subset))


def report_filters(rows: list[dict[str, Any]]) -> None:
    """过滤对比：同一批向量、只改 filters，块级命中率的差。"""
    armed = [row for row in rows if row["chunk_k5_filtered"] != ""]
    print("\n过滤对比（题面能推出 device_type 的条目；两个 arm 共用同一批向量）：")
    if not armed:
        print("  没有可推断过滤条件的条目——这条证据本次取不到，不硬造样本")
        return
    before = sum(int(row["hit_chunk_k5"]) for row in armed)
    after = sum(int(row["chunk_k5_filtered"]) for row in armed)
    print(f"  可推断子集 {len(armed)} 条：过滤前块级 {before}/{len(armed)} = {before / len(armed):.1%}"
          f" → 过滤后 {after}/{len(armed)} = {after / len(armed):.1%}")
    noise_before = sum(int(row["off_type_k5_nofilter"] or 0) for row in armed)
    noise_after = sum(int(row["off_type_k5_filtered"] or 0) for row in armed)
    print(f"  干扰块（top-5 里非本机型的块，不含 common）：过滤前 {noise_before} 块 → 过滤后 {noise_after} 块"
          f"（清掉 {noise_before - noise_after} 块，占过滤前 {((noise_before - noise_after) / noise_before if noise_before else 0):.1%}）")
    if before == after:
        print("  块级命中率没变 → **天花板效应**：目标文档本来就在 top-5 里，过滤的价值只能从"
              "干扰块数量上看，不能从命中率上看。这条否定不了 §9 第 4 项，但它说明命中率"
              "不是验证过滤的正确度量。")
    # 行内值是 int，读 CSV 后才变字符串；这里必须按 int 比，否则 lost/gained 恒为空，
    # 报告会出现"总数从 15.4% 涨到 34.6%，但没有任何条目变化"这种自相矛盾的输出。
    lost = [row["index"] for row in armed if int(row["hit_chunk_k5"]) == 1 and int(row["chunk_k5_filtered"]) == 0]
    gained = [row["index"] for row in armed if int(row["hit_chunk_k5"]) == 0 and int(row["chunk_k5_filtered"]) == 1]
    print(f"  过滤后掉出的条目：{lost or '无'}（期望文档被过滤条件排除，须核对是不是 common 放行没生效）")
    print(f"  过滤后新命中的条目：{gained or '无'}（过滤把干扰块清掉了）")
    print("  注意 inferred_filter 为空的条目不参与本表：拿 expected_source 反推过滤条件会"
          "让这一 arm 自我实现，所以宁可缩小样本。")


def write_csv(rows: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="RAG 层 1 检索命中率（§7.2）")
    parser.add_argument("--stub", action="store_true", help="用 StubEmbedder 离线跑判定器 plumbing，不联网")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条（0 = 全部）")
    parser.add_argument("--verbose", action="store_true", help="逐条打印期望与实际 top-3")
    parser.add_argument("--csv", type=str, default="", help="结果 CSV 路径，默认写进 evals/results/")
    args = parser.parse_args(argv)

    pairs = yaml.safe_load(QA_PATH.read_text(encoding="utf-8"))
    if args.limit:
        pairs = pairs[: args.limit]

    corpus = load_corpus()
    print(f"语料 {len(corpus.chunks)} 块（超限 {len(corpus.over_limit)} 块），问答对 {len(pairs)} 条")

    if args.stub:
        embedder: Embedder = StubEmbedder(dimensions=64)
        title = "STUB（无语义，只用于验判定器与指标区分度）"
    else:
        settings = get_settings()
        api_key = settings.zhipuai_api_key.get_secret_value() if settings.zhipuai_api_key else ""
        # 配置由这里注入给 ZhipuEmbedder：app/rag 不得 import app.core（§12.5 决定四）。
        embedder = ZhipuEmbedder(
            api_key=api_key,
            base_url=settings.zhipuai_api_base,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
            connect_timeout_s=settings.llm_connect_timeout_s,
            read_timeout_s=settings.llm_read_timeout_s,
            max_retries=settings.llm_max_retries,
        )
        title = f"真机 embedding（model={settings.embedding_model}, dim={settings.embedding_dimensions}）"

    rows = await evaluate(embedder, corpus, pairs, verbose=args.verbose, smoke=bool(args.limit))
    report(rows, title=title)
    report_filters(rows)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(args.csv) if args.csv else RESULTS_DIR / f"rag-layer1-{'stub' if args.stub else 'real'}-{stamp}.csv"
    write_csv(rows, path)
    print(f"\nCSV: {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
