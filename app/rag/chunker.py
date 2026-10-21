"""A 案切块器 + 单块超限报警（Day 12 Step 1A）。

**切块规则（A 案，docs/rag-design.md §12.4 裁定）**：以 `##` 二级标题为唯一边界，块内保留
`###` 三级小节；front matter、一级标题与首屏合成声明**不产出块**（它们已经进元数据
`doc_title` / `synthetic`，再切一块只会污染召回）。之所以不按段落切，是因为段落会把规格表
按行拆开——"额定 40–60 °C" 与 "> 100 °C" 落到不同块，T3 型问题命中一块答不出全貌（§5.2 判据①）。

**800 token 超限的判据（写清楚，别靠猜）**：
本项目没有引入任何 tokenizer（1A 零新依赖），因此用估算式：

    estimate_tokens = 汉字数 × 1 + 英文词数 × 1.5，向上取整；标点与空白不计入词数

- "汉字" = CJK 统一表意文字区（U+4E00–U+9FFF）内的字符，一个记 1 token。
- "英文词" = 连续的 ASCII 字母段或连续的数字段，各记 1.5 token。因此 `ALM-T001` 拆成
  ALM / T / 001 三段记 5 token，`100 °C` 记 3 token（° 是符号，不计）。
- 这个口径**故意偏保守**（真实中文 tokenizer 常常 1 汉字 < 1 token），目的是让报警宁可早报、
  而不是漏报后等到检索质量崩了才发现块太大。

超过阈值时**进 `over_limit` 清单报警，不抛异常**：估算器是启发式，把"这块可能需要看看"
升级成"语料加载不了"是反向的过度反应。C 案（超长块按 `###` 再切并回填父标题）的实现被裁定
推迟到报警第一次真响起时——§13.7 实测 8 份文档 48 块、超限块 0，那套递归逻辑目前一次都不会触发。
"""

import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.rag.types import KNOWLEDGE_DIR, Chunk

logger = logging.getLogger("app.rag.chunker")

DEFAULT_TOKEN_LIMIT = 800

_HANZI = re.compile(r"[一-鿿]")
_WORD = re.compile(r"[A-Za-z]+|[0-9]+")
_ALARM_CODE = re.compile(r"ALM-[A-Z]\d{3}")
_FRONT_MATTER = re.compile(r"\A---\n(.*?)\n---\n", re.DOTALL)


@dataclass(frozen=True, slots=True)
class ChunkResult:
    """一次切块的产出。

    `over_limit` 里的元素是 `chunks` 的子集（同一批对象，不是副本），所以调用方可以只管
    用 `chunks` 建索引，另外检查 `over_limit` 是否非空来决定要不要报警。
    """

    chunks: list[Chunk]
    over_limit: list[Chunk]

    @property
    def is_clean(self) -> bool:
        return not self.over_limit


def estimate_tokens(text: str) -> int:
    """按本模块文档字符串的口径估算 token 数（汉字 1、英文词 1.5、标点不计）。"""
    hanzi = len(_HANZI.findall(text))
    words = len(_WORD.findall(text))
    return math.ceil(hanzi + words * 1.5)


def parse_front_matter(markdown: str, *, source_file: str) -> dict[str, object]:
    """读 YAML front matter；缺失即报错。

    front matter 是语料的契约（§5.1 规定六个字段必带，其中 `synthetic` 不是可选项），
    所以这里宁可对不合规的文件硬失败，也不要静默产出一堆 `synthetic=False` 的块——
    那等于把合成数据当真实数据来源标了出去。
    """
    match = _FRONT_MATTER.match(markdown)
    if match is None:
        raise ValueError(f"{source_file}：缺少 YAML front matter（§5.1 规定六个字段必带）")
    data = yaml.safe_load(match.group(1))
    if not isinstance(data, dict):
        raise ValueError(f"{source_file}：front matter 不是映射")
    # 只查"键在不在"，不查值真不真：`synthetic: false` 是合法声明（真实来源），缺键却不是。
    # 缺键往下会变成 bool(None) == False，等于一份没标注的文档自认为"真实数据来源"，
    # 而下游没有任何一处会报这件事——AGENTS.md §13 要的显式标注就是这样丢掉的。
    if "synthetic" not in data:
        raise ValueError(
            f"{source_file}：front matter 缺 synthetic 字段。"
            "缺省会被当作 synthetic=False（真实数据来源），属 fail-open，必须显式声明 true 或 false"
        )
    return data


def normalize_device_types(value: object) -> list[str]:
    """把 front matter 的 `device_type` 归一成列表。

    `valve,sensor` 这种逗号串在这里就变成 `["valve", "sensor"]`——§11.7.3 记的那个
    "进 Milvus 得建成 Array 才能 ARRAY_CONTAINS" 的坑，在类型层一次性解决。
    """
    if isinstance(value, str):
        items: Sequence[object] = value.split(",")
    elif isinstance(value, (list, tuple)):
        items = value
    else:
        raise ValueError(f"device_type 形态不认识：{value!r}")
    return [cleaned for item in items if (cleaned := str(item).strip())]


def _alarm_codes_in(text: str) -> list[str]:
    """从块文本派生告警码，去重且保留出现顺序。

    这不是新增一份真相：码本来就写在正文里（§13.2 的单源归属表把"码的语义"归给
    《告警码手册》，各机型手册 §2 的表里的"告警码"列只是绑定）。派生只是为了让
    `alarm_code` 过滤有东西可匹配。
    """
    seen: list[str] = []
    for code in _ALARM_CODE.findall(text):
        if code not in seen:
            seen.append(code)
    return seen


def chunk_markdown(
    markdown: str,
    *,
    source_file: str,
    token_limit: int = DEFAULT_TOKEN_LIMIT,
) -> ChunkResult:
    """把一份 Markdown 按 `##` 切成块。"""
    front = parse_front_matter(markdown, source_file=source_file)
    doc_title = str(front.get("title") or source_file)
    device_types = normalize_device_types(front.get("device_type"))
    synthetic = bool(front.get("synthetic"))

    lines = markdown[_FRONT_MATTER.match(markdown).end() :].split("\n")
    starts = [index for index, line in enumerate(lines) if line.startswith("## ")]

    chunks: list[Chunk] = []
    for position, start in enumerate(starts):
        end = starts[position + 1] if position + 1 < len(starts) else len(lines)
        text = "\n".join(lines[start:end]).strip()
        if not text:
            continue
        chunks.append(
            Chunk(
                text=text,
                source_file=source_file,
                doc_title=doc_title,
                section=lines[start][len("## ") :].strip(),
                # 每块一份独立列表：frozen dataclass 挡不住就地修改，共享 list 会让一处
                # 误改污染整份索引（chunker 测试里钉着这条）。
                device_type=list(device_types),
                alarm_code=_alarm_codes_in(text),
                synthetic=synthetic,
            )
        )

    over_limit = [chunk for chunk in chunks if estimate_tokens(chunk.text) > token_limit]
    if over_limit:
        # 报警走 log，不走 raise（§12.5 决定三）：超限不阻断功能，raise 会把"语料变长"这件
        # 正常的事直接变成"服务不可用"。但这条必须有记录——报警的失败模式从来不是"报错了"，
        # 而是"什么都没报"，所以有一条 caplog 测试专门盯着这一行是否真的执行。
        logger.warning(
            "%s：%d 块超过 %d token 估算阈值 %s；C 案（按 ### 再切并回填父标题）的实现时机见"
            " docs/rag-design.md §12.4",
            source_file,
            len(over_limit),
            token_limit,
            [chunk.section for chunk in over_limit],
        )
    return ChunkResult(chunks=chunks, over_limit=over_limit)


def load_corpus(
    *,
    files: Sequence[str] | None = None,
    token_limit: int = DEFAULT_TOKEN_LIMIT,
    root: Path = KNOWLEDGE_DIR,
) -> ChunkResult:
    """读整个知识源目录并切块。

    `files` 为 None 时读目录下全部 `*.md`，**按文件名排序**——顺序必须确定，否则评测
    跑两遍的召回次序可能不同。目录不存在时抛 FileNotFoundError：语料是检索的前提，
    静默返回空结果会让"RAG 没召回"看起来像模型问题。
    """
    if files is not None:
        paths = [root / name for name in files]
    else:
        paths = sorted(root.glob("*.md"), key=lambda path: path.name)

    chunks: list[Chunk] = []
    over_limit: list[Chunk] = []
    for path in paths:
        result = chunk_markdown(
            path.read_text(encoding="utf-8"),
            source_file=path.name,
            token_limit=token_limit,
        )
        chunks.extend(result.chunks)
        over_limit.extend(result.over_limit)
    return ChunkResult(chunks=chunks, over_limit=over_limit)
