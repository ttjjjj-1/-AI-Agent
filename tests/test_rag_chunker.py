"""A 案切块器 + 超限报警的守卫（Day 12 Step 1A）。

对应 docs/rag-design.md：§5.2（A 案裁定）、§5.3（六字段元数据 + text = Chunk 七字段）、
§12.4（"只实现 A 案 + 一条单块超 800 token 报警"）、§13.7（48 块、超限块 0 的实测）。

三条纪律写在这里，免得后来人以为是随手写的：

1. **A 案不按 `###` 再切**。§13.7 实测 8 份文档 48 块、无一块超限，C 案的递归切分与父标题
   回填一次都不会触发，所以它的实现成本被裁定为"等报警第一次响起时再说"。
2. **超限是报警，不是异常**。判据超了要能被发现（`over_limit` 里能看到），但不能让加载
   语料这件事整体失败——估算器是启发式，硬失败会把一个"可能需要看看"的问题升级成"跑不了"。
3. **48 这个数字是回归锁**（§13.7 的实测结果）。语料一改它就该变，改了语料而没改这里，
   说明变更没有经过设计文档那一轮。
"""

import pytest

from app.rag.chunker import (
    ChunkResult,
    DEFAULT_TOKEN_LIMIT,
    chunk_markdown,
    estimate_tokens,
    load_corpus,
)

DOC_COUNTS = {
    "A系列压缩机维修手册.md": 5,
    "A系列电机维修手册.md": 6,
    "A系列水泵维修手册.md": 6,
    "A系列阀门与传感器维护手册.md": 6,
    "告警码手册.md": 5,
    "日常巡检与保养SOP.md": 6,
    "故障诊断决策树.md": 7,
    "高温应急处置SOP.md": 7,
}


def _md(front: str, body: str) -> str:
    return f"---\n{front}\n---\n\n# 标题\n\n> **合成数据**：演示用。\n\n{body}"


# ---------------------------------------------------------------- 切块边界（A 案）

def test_按二级标题切_块数等于二级标题数() -> None:
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 1. 适用范围\n\n内容一。\n\n## 2. 运行参数规格\n\n内容二。\n\n## 3. 保养周期\n\n内容三。\n",
    )
    chunks = chunk_markdown(md, source_file="测试手册.md").chunks
    assert len(chunks) == 3
    assert [c.section for c in chunks] == ["1. 适用范围", "2. 运行参数规格", "3. 保养周期"]


def test_块内必须自带标题行_切块后仍读得出是哪一节() -> None:
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 2. 运行参数规格\n\n额定 40–60 °C。\n",
    )
    (chunk,) = chunk_markdown(md, source_file="测试手册.md").chunks
    assert "运行参数规格" in chunk.text, "去掉标题行的块脱离了上下文，正是 §5.2 规则②要防的"


def test_三级标题不再切块_但记进文本且不作为独立块() -> None:
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 3. 常见故障\n\n### 3.1 高温（ALM-T001）\n\n现象 A。\n\n### 3.2 高压（ALM-P001）\n\n现象 B。\n",
    )
    chunks = chunk_markdown(md, source_file="测试手册.md").chunks
    assert len(chunks) == 1, "A 案只按 ## 切；拆成 3.1 / 3.2 是 C 案，已被 §12.4 推迟"
    assert "3.1 高温" in chunks[0].text and "3.2 高压" in chunks[0].text


def test_front_matter_与一级标题和合成声明不产出块() -> None:
    """这些内容已进元数据（doc_title / synthetic），再切成一块只会污染召回。"""
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 1. 适用范围\n\n正文。\n",
    )
    chunks = chunk_markdown(md, source_file="测试手册.md").chunks
    assert len(chunks) == 1
    assert not any("合成数据" in c.text for c in chunks)


def test_没有二级标题的文档产出零块而不是报错() -> None:
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "只有一段话，没有任何章节。\n",
    )
    result = chunk_markdown(md, source_file="测试手册.md")
    assert result.chunks == []
    assert result.over_limit == []


# ---------------------------------------------------------------- 元数据（§5.3）

def test_元数据六字段加文本共七字段_逐一对上_front_matter() -> None:
    md = _md(
        "doc_id: MANUAL-COMP-A\ntitle: A 系列压缩机维修手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 2. 运行参数规格\n\n额定 40–60 °C。\n",
    )
    (chunk,) = chunk_markdown(md, source_file="X.md").chunks
    assert chunk.doc_title == "A 系列压缩机维修手册"
    assert chunk.source_file == "X.md"
    assert chunk.section == "2. 运行参数规格"
    assert chunk.device_type == ["compressor"]
    assert chunk.synthetic is True
    assert "额定 40–60 °C" in chunk.text


def test_多值_device_type_解析成列表而不是逗号串() -> None:
    """§11.7.3 记的那个坑：`valve,sensor` 这个逗号串进 Milvus 必须建成 Array 才能
    ARRAY_CONTAINS。1A 就在类型层解决掉——Chunk 里从来不存在逗号串。"""
    md = _md(
        "doc_id: MANUAL-VS-A\ntitle: A 系列阀门与传感器维护手册\ndevice_type: valve,sensor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 1. 适用范围\n\n正文。\n",
    )
    (chunk,) = chunk_markdown(md, source_file="X.md").chunks
    assert chunk.device_type == ["valve", "sensor"]


def test_每块的_device_type_是独立副本() -> None:
    """list 字段可以被就地修改，frozen dataclass 挡不住它。所以必须断言块之间不共享
    同一个 list——否则一处误改会污染整份索引。"""
    md = _md(
        "doc_id: MANUAL-VS-A\ntitle: 手册\ndevice_type: valve,sensor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 1. 甲\n\n正文。\n\n## 2. 乙\n\n正文。\n",
    )
    a, b = chunk_markdown(md, source_file="X.md").chunks
    assert a.device_type == b.device_type
    a.device_type.append("被改坏了")
    assert b.device_type == ["valve", "sensor"], "两块共用了同一个 list"


def test_alarm_code_从块文本派生_没有码的块是空列表() -> None:
    md = _md(
        "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
        "## 1. 适用范围\n\n只讲范围没有码。\n\n## 3. 常见故障\n\n### 3.1 高温（ALM-T001）\n\n### 3.3 振动（ALM-V001）\n",
    )
    scope, faults = chunk_markdown(md, source_file="X.md").chunks
    assert scope.alarm_code == []
    assert faults.alarm_code == ["ALM-T001", "ALM-V001"], "应去重且按出现顺序"


# ---------------------------------------------------------------- 表格不可拆（§5.2 判据①）

def test_规格表整体在一块里_不会出现答案被劈成两半() -> None:
    """这是 A 案相对 B 案（按段落切）的立命之本：§2 那张表如果被按行切开，
    "额定 40–60" 与 "> 100 严重高温" 会落在不同块，T3 型问题命中一块答不出全貌。"""
    result = load_corpus(files=["A系列压缩机维修手册.md"])
    spec = next(c for c in result.chunks if c.section.startswith("2."))
    for token in ["40–60 °C", "60–80 °C", "> 80 °C", "> 100 °C", "ALM-T001", "ALM-P002"]:
        assert token in spec.text, f"表格被拆散了：{token} 不在同一块"


# ---------------------------------------------------------------- token 估算与报警

@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", 0),
        ("一二三", 3),                      # 每汉字 1
        ("one two three", 5),              # 每英文词 1.5 → ceil(4.5)
        ("！！！，。、；", 0),               # 标点不计
        ("温度 100 °C", 5),                 # 2 汉字 + 100 与 C 两个词 → ceil(2 + 3.0)
        ("ALM-T001", 5),                   # ALM / T / 001 三段 → ceil(4.5)
    ],
)
def test_估算口径_汉字一_英文词一点五_标点不算(text: str, expected: int) -> None:
    assert estimate_tokens(text) == expected


def test_估算随内容单调增长_不会因为加词而变小() -> None:
    short = estimate_tokens("高温告警")
    long = estimate_tokens("高温告警" + "处置步骤说明" * 20)
    assert long > short


def test_超限块进报警清单_且不影响块本身被返回() -> None:
    """报警不是异常：超了要看得见，但语料仍然可用（估算器是启发式，硬失败会升级问题）。"""
    body = "## 1. 超长节\n\n" + ("这是一段会不断重复的中文正文。" * 60) + "\n"
    result = chunk_markdown(
        _md(
            "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
            body,
        ),
        source_file="X.md",
        token_limit=100,
    )
    assert len(result.chunks) == 1, "报警不该丢块"
    assert [c.section for c in result.over_limit] == ["1. 超长节"]


def test_默认阈值是八百_token() -> None:
    assert DEFAULT_TOKEN_LIMIT == 800


def test_超限时日志里必须有记录_报警不许静默(caplog: pytest.LogCaptureFixture) -> None:
    """§12.5 决定三：出口是 log warning 而不是 raise。

    这条测试盯的不是"raise 没被误用"（那由上一条"不丢块"覆盖），而是**报警是否真的发出去**。
    报警最常见的坏法是"写了返回结构、但没人报"——那时语料悄悄变胖，检索质量慢慢烂掉，
    而所有测试仍然全绿。把 logger.warning 那一行删掉，这条就必须红。
    """
    body = "## 1. 超长节\n\n" + ("这是一段会不断重复的中文正文。" * 60) + "\n"
    with caplog.at_level("WARNING", logger="app.rag.chunker"):
        chunk_markdown(
            _md(
                "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: true\n",
                body,
            ),
            source_file="超长手册.md",
            token_limit=100,
        )
    records = [r for r in caplog.records if r.levelname == "WARNING"]
    assert records, "超限了却没有任何 WARNING 记录：报警被静默吞掉"
    message = " ".join(r.getMessage() for r in records)
    assert "1. 超长节" in message and "超长手册.md" in message, f"报警没写清是哪份文件哪一节：{message}"


def test_不超限时不许产生警告日志(caplog: pytest.LogCaptureFixture) -> None:
    """反向也钉住：如果实现改成"每块都报一句"，噪声会让人关掉这条 logger，
    于是真正的超限也一起被忽略。"""
    with caplog.at_level("WARNING", logger="app.rag.chunker"):
        load_corpus()
    assert [r for r in caplog.records if r.levelname == "WARNING"] == []


# ---------------------------------------------------------------- front matter 契约（fail-closed）

def test_缺_synthetic_必须硬失败而不是静默当真实来源() -> None:
    """docstring 承诺"对不合规的文件硬失败"，而 `bool(front.get(...))` 会把缺失变成 False。

    False 的含义是"这是真实数据来源"——一份没标注的合成手册会以真实手册的身份进召回，
    而且下游没有任何地方会报这件事。属 fail-open，与 K-1 / K-3 同类（docs/rag-design.md
    §14.6 附项）。
    """
    front = "doc_id: T-1\ntitle: 测试手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\n"
    with pytest.raises(ValueError, match="synthetic"):
        chunk_markdown(_md(front, "## 一节\n\n内容。"), source_file="T.md")


def test_显式_synthetic_false_仍然合法() -> None:
    """守卫查的是**键在不在**，不是值真不真——否则将来接真实文档那一天直接跑不了。

    这条存在的意义是让上一条不能靠"缺省也 raise、假值也 raise"这种更懒的写法蒙过去。
    """
    front = "doc_id: R-1\ntitle: 真实手册\ndevice_type: compressor\nversion: \"1.0\"\nupdated: \"2026-10-16\"\nsynthetic: false\n"
    result = chunk_markdown(_md(front, "## 一节\n\n内容。"), source_file="R.md")
    assert len(result.chunks) == 1
    assert result.chunks[0].synthetic is False


# ---------------------------------------------------------------- 真实语料回归锁（§13.7）

def test_真实语料切成四十八块_与文档实测一致() -> None:
    result = load_corpus()
    assert isinstance(result, ChunkResult)
    by_file: dict[str, int] = {}
    for chunk in result.chunks:
        by_file[chunk.source_file] = by_file.get(chunk.source_file, 0) + 1
    assert by_file == DOC_COUNTS, "语料块数变了 = 语料结构变了，§13.7 与 §11.1 的判据要一起重看"
    assert len(result.chunks) == 48


def test_真实语料没有一块超限_这正是裁定只实现A案的依据() -> None:
    result = load_corpus()
    assert result.over_limit == [], f"出现超限块就该考虑实现 C 案：{[c.section for c in result.over_limit]}"
    largest = max(estimate_tokens(c.text) for c in result.chunks)
    assert largest < DEFAULT_TOKEN_LIMIT


def test_真实语料全部标记为合成数据() -> None:
    """AGENTS.md §13 不许把假功能当真功能：语料层也要能一键排除合成来源。"""
    assert all(chunk.synthetic for chunk in load_corpus().chunks)
