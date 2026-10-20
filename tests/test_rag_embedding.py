"""StubEmbedder 的确定性守卫（Day 12 Step 1A）。

**为什么这个文件单独存在，以及文件头为什么要写这些**：StubEmbedder 的唯一职责是
"给同样的文本永远返回同样的向量"。最容易踩的做法是用 Python 内置的 `hash()` 当种子：

    vector[i] = hash(text + str(i))          # 看着确定，实则每进程不同

CPython 对 `str` 的 `hash()` 带每进程随机盐（`PYTHONHASHSEED`）。它在**同一个进程内
完全稳定**，所以"同实例调用两次相等""新建实例相等"这类测试**全都会绿**；只有在跨进程
时才暴露不稳定。也就是说：如果桩向量的生成用 `hash()`，本文件下面那条跨进程断言是唯一
能抓住它的测试——而这条断言长得像是"过度设计"，很容易被后来人简化掉。

因此这里明确登记三件事：

1. `app/rag/embedding.py` **必须**用 `hashlib`（不受 PYTHONHASHSEED 影响），不得改成
   内置 `hash()`、`random`、`id()`、时间或任何进程态来源。
2. 下面 `test_stub_embedder_跨进程可复现` 用两个不同的 `PYTHONHASHSEED` 各起一个子进程，
   并与主进程结果比对。**这条测试必须能失败**——它就是为了抓住第 1 条被违反的情形。
3. 这条守卫和 Day 10 给 T2 定的 `zero_discrimination` 是同一类问题：判据本身没有区分度
   （或看起来没有），验收就成了假绿。

将来 1B 接智谱真 embedding 时，本文件仍然有效——它测的是 StubEmbedder，而
StubEmbedder 是离线测试的底座，不能等到有真模型那天才发现它不可复现。
"""

import math
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.rag.embedding import Embedder, StubEmbedder

ROOT = Path(__file__).resolve().parents[1]

# 子进程脚本：只用字面量与 %.12f 格式化，避免花括号与父进程字符串冲突。
_CHILD_SCRIPT = (
    "import asyncio, os, sys\n"
    "sys.path.insert(0, os.environ['RAG_TEST_ROOT'])\n"
    "from app.rag.embedding import StubEmbedder\n"
    "vec = asyncio.run(StubEmbedder(dimensions=8).embed(['确定性']))[0]\n"
    "print(','.join('%.12f' % v for v in vec))\n"
)


def _run_child(hash_seed: str) -> str:
    """在指定 PYTHONHASHSEED 下重新算一遍同一个向量。"""
    env = dict(os.environ, PYTHONHASHSEED=hash_seed, RAG_TEST_ROOT=str(ROOT))
    done = subprocess.run(  # noqa: S603 - 固定解释器与固定脚本，不接受外部输入
        [sys.executable, "-c", _CHILD_SCRIPT],
        capture_output=True,
        text=True,
        check=True,
        env=env,
        cwd=str(ROOT),
    )
    return done.stdout.strip()


async def test_同实例同文本两次结果完全一致() -> None:
    embedder = StubEmbedder(dimensions=16)
    first, second = await embedder.embed(["排气温度 100 °C"]), await embedder.embed(["排气温度 100 °C"])
    assert first == second


async def test_新建实例不携带任何实例态() -> None:
    """新实例、甚至换了 dimensions 的前缀部分，同文本必须给出同样的前 N 维方向。

    只断言"同 dimensions 的两个实例全等"——如果实现里有 dict 缓存顺序、随机初始化之类，
    这条会红。
    """
    a = await StubEmbedder(dimensions=16).embed(["泵体温度"])
    b = await StubEmbedder(dimensions=16).embed(["泵体温度"])
    assert a == b


async def test_stub_embedder_跨进程可复现() -> None:
    """本文件的关键守卫：换进程、换 PYTHONHASHSEED，向量必须一字不差。

    用内置 hash() 实现时，两个子进程的输出必然不同（也大概率与主进程不同），这条直接红。
    """
    seed_zero = _run_child("0")
    seed_one = _run_child("1")
    in_process = ",".join(
        "%.12f" % v for v in (await StubEmbedder(dimensions=8).embed(["确定性"]))[0]
    )
    assert seed_zero == seed_one, "两个不同 hash seed 的子进程结果不同：实现里混进了进程态"
    assert seed_zero == in_process, "子进程与主进程结果不同：同上"


async def test_维度与归一化() -> None:
    dim = 32
    vectors = await StubEmbedder(dimensions=dim).embed(["压缩机", "电机", "阀门"])
    assert [len(v) for v in vectors] == [dim, dim, dim]
    for vec in vectors:
        assert all(math.isfinite(x) for x in vec)
        assert abs(math.sqrt(sum(x * x for x in vec)) - 1.0) < 1e-9, "桩向量必须归一化，余弦才不受模长影响"


async def test_不同文本得到不同向量() -> None:
    vectors = await StubEmbedder(dimensions=32).embed(["高温告警怎么处置", "水泵出口压力偏低怎么办"])
    assert vectors[0] != vectors[1]


async def test_空文本与空列表都不炸() -> None:
    embedder = StubEmbedder(dimensions=8)
    assert await embedder.embed([]) == []
    (blank,) = await embedder.embed([""])
    assert len(blank) == 8
    # 空串的哈希仍然确定，归一化后不应出现全零导致的除零崩溃
    assert abs(math.sqrt(sum(x * x for x in blank)) - 1.0) < 1e-9


async def test_批量返回顺序与输入顺序一致() -> None:
    texts = ["甲", "乙", "丙", "丁"]
    vectors = await StubEmbedder(dimensions=8).embed(texts)
    singles: list[list[float]] = []
    for one in texts:
        singles.extend(await StubEmbedder(dimensions=8).embed([one]))
    assert vectors == singles, "批量结果必须与逐条调用逐位相等，否则索引与文本的对应关系会错"


async def test_stub_声明的维度与实际返回一致() -> None:
    embedder = StubEmbedder(dimensions=12)
    (vector,) = await embedder.embed(["x"])
    assert len(vector) == 12
    assert embedder.dimensions == 12


def test_stub_拒绝非法维度() -> None:
    with pytest.raises(ValueError):
        StubEmbedder(dimensions=0)
    with pytest.raises(ValueError):
        StubEmbedder(dimensions=-8)


def test_embedder_是抽象接口不能被实例化() -> None:
    with pytest.raises(TypeError):
        Embedder()  # type: ignore[abstract]

    class HalfBaked(Embedder):  # 少实现一个成员
        dimensions = 4

    with pytest.raises(TypeError):
        HalfBaked()  # type: ignore[abstract]
