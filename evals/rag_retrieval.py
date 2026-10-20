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

判定口径有两种，同时报：

- **严格**：`source_file` 命中期望文档，且召回块的 `section` 以期望节号开头。
- **宽松**：在严格之外，承认 A 案切块带来的必然错位——`### 4.2` 这类三级小节按 A 案不独立成块
  （§12.4），它的内容在 `## 4. 处置步骤` 这一块里。所以宽松口径允许"该块正文含 `### 节号`"。

**两口径的差值本身是信息**：如果宽松明显高于严格，说明相当多条目在期望一个按当前切块规则
不可能独立成块的小节，那属于**评测口径与切块规则不一致**，不是检索质量差。这个差要报出来，
不许悄悄用宽松那一档当结论。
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
    "smoke",  # 消费者：§7.2 那条"前三条是最易档，不许混算"——--limit 3 跑的条目靠它标出来
    "hit_strict_k1",
    "hit_strict_k3",
    "hit_strict_k5",
    "hit_strict_k10",
    "hit_lenient_k1",
    "hit_lenient_k3",
    "hit_lenient_k5",
    "hit_lenient_k10",
    # 下面两列是**归因用的**，不是命中率的另一种写法。命中率低必须能回答"低在哪一层"：
    # doc_present=0 → 期望文档一个块都没进 top-5（"没送到"）；
    # doc_present=1 而 strict=0 → 送到了这个文档但落在别的节（"送到了没用"或切块粒度问题）。
    "doc_present_k5",
    "cause",
    "top_doc",  # 消费者：人工核对"到底召回了什么"，不看这一列就没法判断失败是真失败
    "top_section",
    "note",
]

# cause 的四个取值，对应四种不同的下一步动作——混成一个"失败"就没法决策。
CAUSE_HIT = "hit"  # 严格口径命中
CAUSE_DOC_MISS = "doc-miss"  # 期望文档完全没进 top-5：查 filters / 语料是否真有该内容 / 嵌入语义
CAUSE_SECTION_OTHER = "section-other"  # 文档进了但节不对：题面与目标节措辞不符，或排序问题
CAUSE_CHUNK_SHAPE = "chunk-shape"
# 第 5 类是 1B 之后补的：期望文档没进 top-5，**但召回上来的文档同样能回答这题**（含答案关键
# token）。那不是检索失败，而是 `expected_source` 写窄了——1B 的 [5][6][9][16][18] 全是这一类。
# 与真正的 doc-miss 分开，才能一眼看出"低命中里有多少是评测集自己的问题"。
CAUSE_JUDGE_NARROW = "judge-narrow"  # 只有宽松口径命中：期望的小节按 A 案不独立成块，是**口径与切块不一致**


async def evaluate(
    embedder: Embedder,
    corpus: ChunkResult,
    pairs: list[dict[str, str]],
    *,
    verbose: bool,
    smoke: bool = False,
) -> list[dict[str, Any]]:
    retriever = await InMemoryRetriever.create(corpus.chunks, embedder)
    # 查询侧一次批量编码（≤64 条/请求由 ZhipuEmbedder 内部分批保证），再按不同 top_k 复用同一排名。
    rows: list[dict[str, Any]] = []
    for index, pair in enumerate(pairs, start=1):
        query = pair["question"]
        ranked = await retriever.search(query, top_k=max(TOP_KS))
        expected, kind = resolve_expected(pair["expected_source"])
        window = ranked[:5]
        docs = {file for file, _ in expected}
        doc_present = int(any(chunk.source_file in docs for chunk in window))
        strict5 = _hit(ranked, expected, lenient=False, k=5)
        lenient5 = _hit(ranked, expected, lenient=True, k=5)
        if kind in {"negative", "unresolved"}:
            cause = kind
        elif strict5:
            cause = CAUSE_HIT
        elif lenient5:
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
            "group": "negative" if kind == "negative" else ("unresolved" if kind == "unresolved" else _group_of(expected)),
            "expected_docs": "|".join(sorted(docs)),
            "expected_sections": "|".join(sorted({section for _, section in expected if section})),
            "smoke": "smoke" if smoke else "",
            "top_doc": window[0].source_file if window else "",
            "top_section": window[0].section if window else "",
            "note": kind,
            "doc_present_k5": "" if kind in {"negative", "unresolved"} else doc_present,
            "cause": cause,
        }
        for k in TOP_KS:
            row[f"hit_strict_k{k}"] = (
                "" if kind in {"negative", "unresolved"} else int(_hit(ranked, expected, lenient=False, k=k))
            )
            row[f"hit_lenient_k{k}"] = (
                "" if kind in {"negative", "unresolved"} else int(_hit(ranked, expected, lenient=True, k=k))
            )
        if verbose:
            print(
                f"[{index:2}] {query}\n     期望={row['expected_docs'] or '—'} §{row['expected_sections'] or '—'}"
                f"  cause={cause}  文档在场={row['doc_present_k5']}"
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
    print("口径：严格 = 文档命中且块 section 以期望节号开头；宽松 = 再承认 `### 节号` 在同块内\n")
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
                f"    k={k:<3} 严格 {_rate(rows, f'hit_strict_k{k}', subset):<18}"
                f" 宽松 {_rate(rows, f'hit_lenient_k{k}', subset)}"
            )
    print("\n按期望文档（严格口径 k=5 / 宽松口径 k=5）：")
    groups = sorted({row["group"] for row in rows})
    for group in groups:
        subset = [row for row in rows if row["group"] == group]
        print(
            f"  {group:<22} n={len(subset):<3}"
            f" 严格 {_rate(rows, 'hit_strict_k5', subset):<18}"
            f" 宽松 {_rate(rows, 'hit_lenient_k5', subset)}"
        )
    unresolved = [row for row in rows if row["note"] == "unresolved"]
    if unresolved:
        print("\n解析不出期望文档的条目（判据可信度问题，不算检索失败）：")
        for row in unresolved:
            print(f"  [{row['index']}] {row['question']}")

    # 归因表：命中率只说"低不低"，这张表说"低在哪一层"，两者的下一步动作完全不同。
    print("\n归因（严格口径 k=5，仅 positive 条目）：")
    causes = (
        (CAUSE_HIT, "命中", "无需动作"),
        (CAUSE_CHUNK_SHAPE, "仅宽松口径命中", "口径与切块不一致：期望的三级小节按 A 案不独立成块，改判定或改切块，不是改 embedding"),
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

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = Path(args.csv) if args.csv else RESULTS_DIR / f"rag-layer1-{'stub' if args.stub else 'real'}-{stamp}.csv"
    write_csv(rows, path)
    print(f"\nCSV: {path.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
