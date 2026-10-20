"""§5.5 入库前置检查的 pytest 包装（Day 12 Step 1B 之后）。

这个文件的存在理由：**§5.5 那三条问题以前只是文档里的文字**，第五批靠人肉执行还漏跑了
第 ③ 问，1B 评测里 5 条题因此被误判成检索失败。文档纪律不配成为机制，所以搬进 `evals/`
并由这里每次 pytest 都跑一遍。

两类测试缺一不可：

1. **对真实数据断言"当前无违规"**——它会在下一次改语料或改问答对时变红。
2. **对合成数据断言"违规时确实会红"**（`test_R1_R3_R4_都必须能失败`）。只跑第 1 类的话，
   一个永远返回空清单的检查器也能"全绿"——这正是 §7.1 说的"判据必须有区分度"。
"""

import pytest

from evals import check_qa_expectations as cq


def test_真实语料与问答对必须零违规() -> None:
    problems, _ambiguities = cq.check_all()
    assert problems == [], "§5.5 机械检查失败：\n" + "\n".join(problems)


def test_K2同步串计数仍等于登记值() -> None:
    """R2 的登记值就是 K-2 的守卫值。这条单独拆出来，是为了让"漂了"这种失败一眼可读。"""
    corpus = cq.load_corpus()
    bundle = "\n".join(corpus.values()) + cq.QA_PATH.read_text(encoding="utf-8")
    plain = bundle.replace("`", "").replace("**", "")
    for phrase, expected_count in cq.K2_SYNC_STRINGS.items():
        assert plain.count(phrase) == expected_count, f"同步串漂了：{phrase[:20]}…"


def test_反例点名的文档一旦入库_R1必须变红(monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = {"A系列电机维修手册.md": "## 1. 适用范围\n\n正文。\n"}
    pairs = [
        {
            "question": "电机的额定温度范围是多少？",
            "expected_source": "知识库中没有对应文档（《A 系列电机维修手册》尚未造）",
            "expected_answer": "应当说明查不到。",
        }
    ]
    monkeypatch.setattr(cq, "load_corpus", lambda: corpus)
    monkeypatch.setattr(cq, "load_pairs", lambda: pairs)
    problems, _ = cq.check_all()
    assert any(problem.startswith("R1") for problem in problems), problems


def test_期望写了不存在的节号_R3必须变红(monkeypatch: pytest.MonkeyPatch) -> None:
    corpus = {"告警码手册.md": "## 1. 告警码总表\n\n只有第一节。\n"}
    pairs = [
        {
            "question": "甲",
            "expected_source": "告警码手册.md §7.3",
            "expected_answer": "告警码 ALM-T001 的含义。",
        }
    ]
    monkeypatch.setattr(cq, "load_corpus", lambda: corpus)
    monkeypatch.setattr(cq, "load_pairs", lambda: pairs)
    problems, _ = cq.check_all()
    assert any(problem.startswith("R3") for problem in problems), problems


def test_期望文档答不出这题_R4必须变红(monkeypatch: pytest.MonkeyPatch) -> None:
    """这是 1B 那 5 条的**反向**保险：真出现"期望文档里根本没有答案材料"时，必须抓得住，
    否则 R4 就退化成摆设。"""
    corpus = {
        "A系列压缩机维修手册.md": "## 2. 运行参数规格\n\n额定 40–60 °C。\n",
        "A系列电机维修手册.md": "## 2. 运行参数规格\n\n额定 40–60 °C。\n",
    }
    pairs = [
        {
            "question": "绕组绝缘电阻低于多少禁止启动？",
            "expected_source": "A系列压缩机维修手册.md §2",
            "expected_answer": "低于 5 MΩ 禁止启动。",
        }
    ]
    monkeypatch.setattr(cq, "load_corpus", lambda: corpus)
    monkeypatch.setattr(cq, "load_pairs", lambda: pairs)
    problems, _ = cq.check_all()
    assert any(problem.startswith("R4") for problem in problems), problems


def test_斜杠分隔的节号不许被静默丢弃() -> None:
    """1B 判据 bug ②的回归测试：`§2 表 / §3.2` 过去会退化成"只要求文档"，节号要求消失、
    判据变松、命中率虚高。"""
    expected, kind = cq.resolve_expected("A系列压缩机维修手册.md §2 表 / §3.2")
    assert kind == "positive"
    sections = {section for _, section in expected}
    assert sections == {"2", "3.2"}, sections


def test_组短语与具体文档混排时节号不许错挂() -> None:
    """1B 判据 bug ①的回归测试：§2.3 属于告警码手册，不能被挂到四份机型手册身上。"""
    expected, kind = cq.resolve_expected(
        "《A 系列告警码手册》§2.3 + 各机型手册《严重高温处置》"
    )
    assert kind == "positive"
    pairs = set(expected)
    assert ("告警码手册.md", "2.3") in pairs, pairs
    assert all(section is None for doc, section in pairs if doc != "告警码手册.md"), pairs


def test_解析不出文档时归为unresolved而不是命中或失败() -> None:
    expected, kind = cq.resolve_expected("某个不存在的手册名 §9")
    assert expected == [] and kind == "unresolved"


def test_反例条目一律归为negative() -> None:
    for marker in cq.NEGATIVE_MARKERS:
        _expected, kind = cq.resolve_expected(f"知识库里 {marker}（其它说明）")
        assert kind == "negative", marker


def test_强口径只留能证明可答的token() -> None:
    """`judge-narrow` 归因用强口径：4-gram 的字面巧合不能算"这份也能答"，否则随机排序
    （桩向量）也能把 26 条判成评测集问题，分类就失去意义。"""
    answer = "低于 5 MΩ 禁止启动，须由值班长确认后停机。"
    strong = cq.answer_tokens(answer, strong_only=True)
    loose = cq.answer_tokens(answer)
    assert "5 MΩ" in strong, "带单位数值必须算强证据"
    assert "值班长" in strong, "独有专名必须算强证据"
    # "禁止启动"这类中文 4-gram 不在白名单里，强口径**故意排除**：它是字面巧合的主要来源。
    assert "禁止启动" not in strong
    assert "禁止启动" in loose, "全量口径仍然保留 4-gram，R4 需要它的宽松容忍度"
    assert len(loose) > len(strong)


def test_纯套话答案一定被R4标记(monkeypatch: pytest.MonkeyPatch) -> None:
    """不要求"抽不到 token"（4-gram 总会抽到点东西），要求的是**结果一定被拦住**：
    答案里没有任何可在文档中核对的内容时，R4 必须报这条。"""
    corpus = {"A系列压缩机维修手册.md": "## 2. 运行参数规格\n\n额定 40–60 °C。\n"}
    pairs = [
        {
            "question": "甲",
            "expected_source": "A系列压缩机维修手册.md §2",
            "expected_answer": "应当明确说明，不得编造。",
        }
    ]
    monkeypatch.setattr(cq, "load_corpus", lambda: corpus)
    monkeypatch.setattr(cq, "load_pairs", lambda: pairs)
    problems, _ = cq.check_all()
    assert any(problem.startswith("R4") for problem in problems), problems
