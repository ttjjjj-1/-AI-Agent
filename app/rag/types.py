"""RAG 检索层的值对象（Day 12 Step 1A）。

`Chunk` 的七个字段 = docs/rag-design.md §5.3 定的六个元数据字段 + 正文。之所以要把它们
定成显式类型而不是沿用"逗号串字符串"，是因为 §11.7.3 记下过一个迁移坑：语料 front matter
里 `device_type: valve,sensor` 是一个字符串，而任何按数组匹配的检索层（Milvus 的 Array 字段、
SQL 的数组列）都需要多个值。类型层解决一次，比每个实现各自拆字符串可靠。

两个必须知道的取舍：

1. `device_type` / `alarm_code` 是 `list[str]`，因此 **frozen 只保证字段不被重新赋值，
   不保证列表内容不被就地修改**，也因此 `Chunk` **不可 hash**（`hash(chunk)` 抛 TypeError）。
   需要去重时用 `(source_file, section)` 作键，不要试图把 Chunk 放进 set。
   这条由 `tests/test_rag_retriever.py` 与 chunker 的"独立副本"测试共同守住。
2. 这里不放 `score` 字段。检索结果的排序由 `Retriever.search` 返回列表的顺序表达，
   把分数做成 Chunk 的一部分会让"距离"这种实现细节透出接口——而 §6.1 第 2 条要求
   任何向量库的返回类型都不得泄漏到 Tool 层。
"""

from dataclasses import dataclass
from pathlib import Path

# 知识源目录（与 .gitignore 的精确白名单同一处约定，见 docs/rag-design.md §9 第 9 项）。
KNOWLEDGE_DIR = Path(__file__).resolve().parents[2] / "data" / "knowledge"


@dataclass(frozen=True, slots=True)
class Chunk:
    """一个检索块：正文 + 六个元数据字段。

    字段语义：
    - `text`：块正文，含它自己的 `##` 标题行（切块后必须自带上下文，§5.2 规则②）。
    - `source_file`：语料文件名，用于溯源与去重。
    - `doc_title`：citation 显示用（AGENTS.md §8 要求给来源）。
    - `section`：节号 + 节名，citation 的细粒度定位。
    - `device_type`：适用的设备类型；`common` 表示全机型通用，多值如 `["valve", "sensor"]`。
    - `alarm_code`：块内出现的告警码，无则为空列表。**空列表表示"未标注"，不是"适用所有码"**
      ——这个区别决定了过滤语义，见 `app/rag/retriever.py` 模块文档。
    - `synthetic`：继承 front matter 的合成标记，将来可一键排除合成来源。
    """

    text: str
    source_file: str
    doc_title: str
    section: str
    device_type: list[str]
    alarm_code: list[str]
    synthetic: bool
