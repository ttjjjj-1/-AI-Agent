"""Day 8 Step 2（A 方案）：用本地慢服务器证明超时与重试由配置控制。

零网络、零真实扣费、可复现，因此永久留在 pytest 里。
核心断言不是"抛了超时异常"，而是**服务器收到了几次请求**：
max_retries=1 → 2 次；max_retries=0 → 1 次。这才证明重试次数是我们的配置在管，
而不是 openai SDK 的默认值 2（那会得到 3 次）。
"""

import ast
import asyncio
import contextlib
from pathlib import Path
from time import perf_counter

import pytest
from openai import APITimeoutError

from app.core import llm as llm_module
from app.core.config import Settings
from app.core.llm import LLMConfigError, chat, get_llm

FAKE_KEY = "fake-key-never-real"
SERVER_HOLD_SECONDS = 2.0
READ_TIMEOUT_S = 0.2


@pytest.fixture
async def slow_server():
    """接受连接、读完请求头、然后死睡不回话 —— 制造真正的读超时。

    刻意不立即 close：那会让客户端收到连接错误而不是超时，测到的是另一条代码路径。
    """
    received: list[str] = []
    tasks: set[asyncio.Task] = set()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            if head.startswith(b"POST"):
                received.append(head.splitlines()[0].decode(errors="replace"))
            await asyncio.sleep(SERVER_HOLD_SECONDS)   # 不回复，制造真正的读超时
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            # 必须在 finally 里关连接：任务被取消时如果留着 transport 打开，
            # server.wait_closed() 会一直等下去（我第一次跑就是这样挂死的）。
            with contextlib.suppress(Exception):
                writer.close()

    server = await asyncio.start_server(
        lambda r, w: tasks.add(asyncio.create_task(handle(r, w))), "127.0.0.1", 0
    )
    port = server.sockets[0].getsockname()[1]
    try:
        yield received, port
    finally:
        # 顺序很重要：先取消 handler 任务，再关服务器。反过来写的话
        # Python 3.12 的 wait_closed() 会等每个 handler 睡满 SERVER_HOLD_SECONDS。
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        server.close()
        with contextlib.suppress(Exception, asyncio.TimeoutError):
            await asyncio.wait_for(server.wait_closed(), timeout=1.0)


def _client_for(port: int, retries: int):
    """走真实构造路径 get_llm()，只把配置换成本地地址与极小超时。"""
    settings = Settings(
        zhipuai_api_key=FAKE_KEY,
        zhipuai_api_base=f"http://127.0.0.1:{port}/v1",
        llm_connect_timeout_s=5.0,
        llm_read_timeout_s=READ_TIMEOUT_S,
        llm_max_retries=retries,
    )
    llm_module.get_settings = lambda: settings  # type: ignore[assignment]
    get_llm.cache_clear()
    return get_llm()


@pytest.fixture(autouse=True)
def restore_get_settings():
    original = llm_module.get_settings
    yield
    llm_module.get_settings = original  # type: ignore[assignment]
    get_llm.cache_clear()


@pytest.mark.parametrize(
    ("retries", "expected_requests"),
    [(0, 1), (1, 2)],
    ids=["no-retry-makes-1-request", "one-retry-makes-2-requests"],
)
async def test_retry_count_comes_from_config_not_sdk_default(slow_server, retries, expected_requests):
    received, port = slow_server
    client = _client_for(port, retries)

    with pytest.raises(APITimeoutError):
        await chat(client, system="s", user="u", model="glm-test")

    assert len(received) == expected_requests, (
        f"配置说 max_retries={retries} 应当产生 {expected_requests} 次请求，"
        f"实际 {len(received)} 次；SDK 默认是 2（会得到 3 次）"
    )
    assert all("POST /v1/chat/completions" in line for line in received)


async def test_timeout_bounds_the_wait(slow_server):
    """整轮耗时必须远小于 SDK 默认的 600s 读超时，否则这三项配置是装饰品。"""
    received, port = slow_server
    client = _client_for(port, 1)

    started = perf_counter()
    with pytest.raises(APITimeoutError):
        await chat(client, system="s", user="u", model="glm-test")
    elapsed = perf_counter() - started

    assert elapsed < 2.0, f"耗时 {elapsed:.1f}s 说明超时没有生效"
    assert elapsed >= 2 * READ_TIMEOUT_S, "两次尝试都应各自撞到读超时"


async def test_timeout_error_text_does_not_carry_the_key(slow_server):
    _, port = slow_server
    client = _client_for(port, 0)

    with pytest.raises(APITimeoutError) as exc_info:
        await chat(client, system="s", user="u", model="glm-test")

    assert FAKE_KEY not in str(exc_info.value)


def test_empty_base_url_is_rejected(monkeypatch):
    """base_url 为空必须拒，不能让 openai 回落到 api.openai.com 把智谱 key 发出去。"""
    monkeypatch.setattr(
        llm_module,
        "get_settings",
        lambda: Settings(zhipuai_api_key=FAKE_KEY, zhipuai_api_base="   "),
    )

    with pytest.raises(LLMConfigError) as exc_info:
        get_llm()

    assert "ZHIPUAI_API_BASE" in str(exc_info.value)
    assert FAKE_KEY not in str(exc_info.value)


def test_get_llm_has_no_hardcoded_endpoint():
    """get_llm 里不许出现任何端点字面量，base_url 只能来自配置。

    用 AST 取字面量而不是扫文本：注释里正写着 api.openai.com 来解释风险，
    扫文本会把解释当成违规（Day 5 已经为此改过一次守卫）。
    """
    tree = ast.parse(Path(llm_module.__file__).read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "get_llm")

    literals = {node.value for node in ast.walk(fn) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert not [text for text in literals if "://" in text or text.startswith("http")], (
        f"get_llm 中出现硬编码端点字面量: {[t for t in literals if '://' in t]}"
    )

    call = next(
        node
        for node in ast.walk(fn)
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "OpenAI"
    )
    base_url = next(kw.value for kw in call.keywords if kw.arg == "base_url")
    assert isinstance(base_url, ast.Attribute) and isinstance(base_url.value, ast.Name)
    assert base_url.value.id == "settings" and base_url.attr == "zhipuai_api_base"
