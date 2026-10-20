"""`expected_source` / `expected_answer` 的**唯一解析与核对口径**（§5.5 的机械实现）。

**为什么要有这个文件**：§5.5 那三条问题原本只是 `docs/rag-design.md` 里的段落，靠人在动手前
"记得去问一遍"。第五批就是这么漏掉的——我跑了 ①②（发现并改掉了第 27 条的前提），漏跑了 ③，
于是 1B 评测里 5 条题被判成 doc-miss，根因其实在评测集自己。**写在文档里的纪律不配成为机制：
只要它依赖"下次还记得"，就迟早会失效。**

本模块是**唯一的**期望解析处：`evals/rag_retrieval.py` 从这里 import `resolve_expected` 与
`answer_tokens`。1B 判据 bug 的根因就是评测器自己写了一套解析；两处各写各的，必然对同一条
`expected_source` 得出不同结论——那正是我们想抓的错误，所以不许有第二套。

| 规则 | 断言 | 抓的是哪类真实失效 |
|---|---|---|
| R1 | 反例条目点名的文档，今天必须仍然不存在 | 第 27 条那种：文档一入库，反例的判定方向当场反转 |
| R2 | K-2 同步串命中次数必须等于登记值 | 有人逐字复述规则句，守卫计数漂走、从此永远绿 |
| R3 | 期望里每个 (文档, 节号) 必须在语料里真的存在 | 期望写了个不存在的节号 |
| R4 | 被点名的文档里至少有一份含 `expected_answer` 的关键 token | 期望文档根本答不出这道题 |
| R5 | **报告项，不判失败**：还有哪些文档也能答 | 见下面专门说明 |

**R5 为什么不做成断言**：实测在 59 条上命中 55 条。原因是 K-3——五类机型的三通道阈值逐字
相同，任何"额定/预警/告警"类 token 都天然多文档共享。**"多来源必须穷举"这条断言被 K-3 直接
废掉了**：它不是抓到了问题，而是把语料的固有性质全报成问题。一个 96% 命中的门禁等于没有门禁，
还顺手训练大家忽略它。所以 R5 只出报告；真正要机械抓"期望过窄"的地方挪进评测器的
`judge-narrow` 归因——那里拿实际召回结果当证据，不是静态字面比对。

关键 token 的抽取口径是显式的：告警码 / 型号 / 设备编号 / `priority=xxx`、带单位数值、ASCII
专名、中文**滑窗 4-gram**（不抽整段：文档写"多因出口阀未全开"、答案写"多为…"，整段会把
措辞差异误判成内容缺失），并剔掉"应当明确说明""不得编造"这类判据套话——否则每份文档都
"含 token"，检查器就成了永真（§7.1 说的"判据没有区分度"正是这个样子）。
"""

import io
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
KNOWLEDGE_DIR = REPO_ROOT / "data" / "knowledge"
QA_PATH = KNOWLEDGE_DIR / "qa-pairs.yaml"

# ---------------------------------------------------------------- 期望解析
# 反例条目靠这些字样识别：正确答案是"库里没有"，层 1 的"必须召回某文档"对它不适用。
NEGATIVE_MARKERS = ("没有对应文档", "无厂商内容", "无出厂日期字段", "知识库中没有")
# 写反例时常用的"某手册尚未造"表述；R1 检查它点名的文档是否已经出现。
_ABSENT_DOC_HINT = re.compile(r"《([^》]{2,30}?)》")
_SECTION = re.compile(r"§(\d+(?:\.\d+)*)")

# 期望文档的别名 → 语料文件名。顺序有意义：先长后短，避免"电机"抢在"A 系列电机维修手册"之前。
_DOC_ALIASES: list[tuple[str, str]] = [
    ("A系列压缩机维修手册", "A系列压缩机维修手册.md"),
    ("A系列电机维修手册", "A系列电机维修手册.md"),
    ("A系列水泵维修手册", "A系列水泵维修手册.md"),
    ("A系列阀门与传感器维护手册", "A系列阀门与传感器维护手册.md"),
    ("压缩机", "A系列压缩机维修手册.md"),
    ("电机", "A系列电机维修手册.md"),
    ("水泵", "A系列水泵维修手册.md"),
    ("阀门", "A系列阀门与传感器维护手册.md"),
    ("传感器", "A系列阀门与传感器维护手册.md"),
    ("告警码", "告警码手册.md"),
    ("巡检", "日常巡检与保养SOP.md"),
    ("决策树", "故障诊断决策树.md"),
    ("高温应急", "高温应急处置SOP.md"),
    ("应急", "高温应急处置SOP.md"),
]
_MODEL_FOUR = (
    "A系列压缩机维修手册.md",
    "A系列电机维修手册.md",
    "A系列水泵维修手册.md",
    "A系列阀门与传感器维护手册.md",
)
_DOC_GROUPS: list[tuple[str, tuple[str, ...]]] = [
    ("四份机型手册", _MODEL_FOUR),
    ("各机型手册", _MODEL_FOUR),
    ("机型手册", _MODEL_FOUR),
]


def _compact(text: str) -> str:
    return re.sub(r"[\s《》\"“”']", "", text)


def resolve_expected(expected_source: str) -> tuple[list[tuple[str, str | None]], str]:
    """把自由文本的 `expected_source` 解析成 (期望 (文档, 节号) 列表, 归类标签)。

    **按分隔符切段逐段解析，不整串扫描**。第一版整串扫描出过两个真 bug：

    1. 第 35 条的期望是"《告警码手册》§2.3 + 各机型手册《严重高温处置》"，整串扫描时
       "各机型手册"先命中、把四份机型文档填满，再把唯一那个 §2.3 **错挂到四份机型手册上**
       （它们根本没有 §2.3），真正的告警码手册期望被丢掉。
    2. `§2 表 / §3.2` 这种斜杠分隔的节号，落到"数量对不上就退化成只要求文档"的分支，
       **节号要求被静默丢弃 → 判据变松、命中率虚高**。

    两个都是"指标悄悄变好看"的方向，所以分隔符同时认 `+` 与 `/`，并允许" / §3.2"这类只有
    节号的续段沿用上一段的文档。解析不出任何文档时返回空列表 + `unresolved`：**绝不把
    "我解析不动"算成检索失败，也不算成命中**。
    """
    if any(marker in expected_source for marker in NEGATIVE_MARKERS):
        return [], "negative"

    wanted: list[tuple[str, str | None]] = []
    context: list[str] = []
    for segment in re.split(r"\s+[+/]\s+", expected_source):
        compact = _compact(segment)
        sections = _SECTION.findall(segment)
        files: list[str] = []
        for phrase, group_files in _DOC_GROUPS:
            if _compact(phrase) in compact:
                files.extend(group_files)
        if not files:
            for phrase, file in _DOC_ALIASES:
                if _compact(phrase) in compact and file not in files:
                    files.append(file)
        if not files and sections and context:
            wanted.extend((file, sections[0]) for file in context)
            continue
        if not files:
            continue  # 这一段讲的是库内数据或工具调用，不是检索期望
        context = files
        if len(sections) == 1:
            wanted.extend((file, sections[0]) for file in files)
        elif len(sections) == len(files):
            wanted.extend(zip(files, sections, strict=True))
        else:
            wanted.extend((file, None) for file in files)
    if not wanted:
        return [], "unresolved"
    return wanted, "positive"


# ---------------------------------------------------------------- 答案关键 token
_TOKEN_CODE = re.compile(r"(?:ALM-[A-Z]\d{3}|SC-[A-Z]?\d{2,4}|A-\d{3}|priority=[a-z]+)")
_TOKEN_ASCII = re.compile(r"[A-Za-z][A-Za-z_]{2,}")
_TOKEN_UNITED = re.compile(
    r"\d+(?:\.\d+)?\s*(?:°C|MPa|mm/s|MΩ|%|滴/分钟|运行小时|小时|分钟)"
)
_TOKEN_CJK_RUN = re.compile(r"[一-鿿]{4,}")
# 各文档独有的判据用词：出现即说明该文档能回答这个问题。
_DISTINCT_TERMS = (
    "priority=critical", "不得自行停机", "不得自行停泵", "立即停机", "泵腔灌满", "禁止干转",
    "零点漂移", "内泄漏", "汽蚀", "绝缘电阻", "三相电流", "值班长", "排气压力", "机组振动",
    "机座振动", "基座振动", "执行机构振动", "被测点温度", "机壳温度", "泵体温度", "阀体温度",
    "供电电压", "采样丢失率", "机械密封", "填料", "开度反馈", "恢复时间字段为空", "历史序列",
    "润滑脂", "滤网", "冷却器", "润滑油", "对中",
)
# 判据套话：在任何文档里都找不到，留着只会让 R4 变成"永远抽不到 token"。
_NOISE = (
    "应当明确说明", "不得编造", "不得把", "应回答", "不能这样推断", "不可以", "做不到",
    "发现不了", "先不开", "意味着", "判定成立后", "标准输出是", "必须先用", "结论仍须包含",
    "不得用一个可能原因代替", "取自决策树对应分支", "依据的实测值或现场记录",
    "下一步动作及其风险等级", "当前所处档位", "不得据此",
)


def answer_tokens(answer: str, *, strong_only: bool = False) -> list[str]:
    """从 `expected_answer` 抽出能在文档里核对的关键 token。抽不到就返回空列表。

    `strong_only=True` 只留**能证明"这份文档确实答得了这题"**的那一类：告警码、型号、设备
    编号、带单位数值、以及 `_DISTINCT_TERMS` 里的独有专名。中文 4-gram 被排除在外——它是
    字面巧合的主要来源（`judge-narrow` 分类第一版就是被 4-gram 拖到过宽，桩向量随机排序都能
    命中 26 条）。R4 用全量口径（要够宽松才不会把措辞差异判成内容缺失），归因用强口径。
    """
    raw: set[str] = set(_TOKEN_CODE.findall(answer))
    raw.update(match.group().strip() for match in _TOKEN_UNITED.finditer(answer))
    raw.update(_TOKEN_ASCII.findall(answer))
    raw.update(term for term in _DISTINCT_TERMS if term in answer)
    for chunk in re.split(r"[，。；：、（）()\s]+", answer):
        for start in range(len(chunk) - 3):
            gram = chunk[start : start + 4]
            if _TOKEN_CJK_RUN.fullmatch(gram):
                raw.add(gram)
    strong = (
        set(_TOKEN_CODE.findall(answer))
        | {m.group().strip() for m in _TOKEN_UNITED.finditer(answer)}
        | {term for term in _DISTINCT_TERMS if term in answer}
    )
    if strong_only:
        return sorted(strong)
    kept: set[str] = set()
    for token in raw:
        if token in _DISTINCT_TERMS or token.startswith(("ALM-", "SC-", "A-")):
            kept.add(token)  # 码、型号、设备编号本身就是强证据，不做噪声过滤
        elif not any(token in noise for noise in _NOISE):
            # 方向是"这个 gram 只是某句套话的一部分"才剔掉。写成反方向（noise in token）
            # 会一个都剔不掉——4-gram 永远比整句短，噪声过滤当场失效，R4 退化成"什么都能抽到"。
            kept.add(token)
    return sorted(kept)


# ---------------------------------------------------------------- 核对规则
K2_SYNC_STRINGS: dict[str, int] = {
    "12 小时内出现 3 次及以上 critical 等级的 ALM-T001 且均未恢复": 9,
}


def load_corpus() -> dict[str, str]:
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(KNOWLEDGE_DIR.glob("*.md"), key=lambda p: p.name)
    }


def load_pairs() -> list[dict[str, Any]]:
    return yaml.safe_load(io.open(QA_PATH, encoding="utf-8"))


def docs_with_token(corpus: dict[str, str], token: str) -> list[str]:
    return sorted(name for name, text in corpus.items() if token in text)


def referenced_docs(expected_source: str) -> list[str]:
    expected, kind = resolve_expected(expected_source)
    if kind != "positive":
        return []
    return sorted({doc for doc, _ in expected})


def doc_has_section(corpus: dict[str, str], doc: str, section: str) -> bool:
    """该文档里是否真有这一节（`## section` 或 `### section`）。"""
    text = corpus.get(doc, "")
    return bool(re.search(rf"^#{{2,3}} {re.escape(section)}[ .]", text, re.MULTILINE))


def check_all() -> tuple[list[str], dict[int, list[str]]]:
    """返回 (违规清单, R5 歧义报告)。违规清单为空 = 硬规则全过。"""
    corpus = load_corpus()
    pairs = load_pairs()
    problems: list[str] = []
    ambiguities: dict[int, list[str]] = {}

    for index, pair in enumerate(pairs, start=1):
        source = pair["expected_source"]
        if not any(marker in source for marker in NEGATIVE_MARKERS):
            continue
        for hint in _ABSENT_DOC_HINT.findall(source):  # R1
            normalized = hint.replace(" ", "")
            if any(normalized == name.removesuffix(".md").replace(" ", "") for name in corpus):
                problems.append(f"R1 第 {index} 条：反例前提已失效——《{hint}》现在已在语料里")

    bundle = "\n".join(corpus.values()) + io.open(QA_PATH, encoding="utf-8").read()
    plain = bundle.replace("`", "").replace("**", "")
    for phrase, expected_count in K2_SYNC_STRINGS.items():  # R2
        actual = plain.count(phrase)
        if actual != expected_count:
            problems.append(
                f"R2：同步串命中 {actual} 次，登记值 {expected_count}——有人只改了一部分，"
                "守卫已失去区分度（§8.3 K-2）"
            )

    for index, pair in enumerate(pairs, start=1):
        source, answer = pair["expected_source"], pair["expected_answer"]
        if any(marker in source for marker in NEGATIVE_MARKERS):
            continue
        docs = referenced_docs(source)
        if not docs:
            problems.append(f"R3 第 {index} 条：expected_source 解析不出任何文档（{source[:40]}）")
            continue
        for doc, section in sorted(set(resolve_expected(source)[0])):  # R3
            if section and not doc_has_section(corpus, doc, section):
                problems.append(f"R3 第 {index} 条：{doc} 里没有 §{section} 这一节")
        tokens = answer_tokens(answer)
        if not tokens:
            problems.append(f"R4 第 {index} 条：抽不到可核对的关键 token，判定退化成无法验证")
            continue
        answerable = {doc for token in tokens for doc in docs_with_token(corpus, token)}
        if not (set(docs) & answerable):  # R4
            problems.append(
                f"R4 第 {index} 条：被点名的文档里没有一份含答案 token（可答性存疑）：{tokens[:4]}"
            )
        unlisted = sorted(answerable - set(docs))
        if unlisted:
            ambiguities[index] = unlisted  # R5：只报告
    return problems, ambiguities


def main(argv: Iterable[str] = ()) -> int:
    problems, ambiguities = check_all()
    if problems:
        print(f"§5.5 机械检查发现 {len(problems)} 项（另有 R5 报告项 {len(ambiguities)} 条）：")
        for line in problems:
            print("  -", line)
        return 1
    print(
        "§5.5 机械检查全过（R1 反例前提 / R2 同步串 / R3 节号存在 / R4 可答性）；"
        f"R5 报告项 {len(ambiguities)} 条——K-3 之下这是常态，理由见模块文档字符串，不判失败"
    )
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv[1:]))
