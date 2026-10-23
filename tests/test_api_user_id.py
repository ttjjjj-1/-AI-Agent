"""Day 14 B 线：`user_id` 的 API 契约（省略继承 / 显式相同 / 显式不同 409）。

全桩、零数据库：用 `_FakeGraph` + httpx ASGITransport，不依赖 `api_client`
（那个夹具会连测试库），所以这个文件可以在没有 PostgreSQL 的机器上单独跑。

钉住的设计（docs/longterm-memory-design.md §1.4）：
- 新会话：请求里的 user_id 写进初始 state（None = 匿名）；
- 续会话省略：继承 checkpoint，graph_input 只传 user_input，不覆盖；
- 续会话显式相同：正常续用，同样不写 state（user_id 由 checkpoint 继承）；
- 续会话显式不同（含 stored None 与显式值）：409，且不 invoke 图；
- 既有顺序不变：未知 thread 先 404，pending 先 409；
- 响应仍是五项，不回显 user_id。
"""

from types import SimpleNamespace

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.deps import get_agent_graph
from app.main import app as fastapi_app

URL = "/api/v1/agent/chat"

# 与真实管线一样：本轮产物由 turn_boundaries 切片；errors 空 → answer_status=ok。
_TURN_OUT = {
    "final_answer": "本轮结论。",
    "errors": [],
    "turn_boundaries": {"errors": 0},
}


def _thread_id(config: dict) -> str:
    return config["configurable"]["thread_id"]


class _FakeGraph:
    """只实现路由用到的两个方法：aget_state / ainvoke。

    `ainvoke` 的入参原样记录，这就是"路由到底把什么写进 state"的观测口；
    它模拟图的合并语义（新输入覆盖同名键，其余保留），因此 `turn_start 不重置
    user_id` 的继承行为在桩里也成立。
    """

    def __init__(self) -> None:
        self._states: dict[str, dict] = {}
        self._interrupts: dict[str, tuple] = {}
        self.calls: list[dict] = []

    def seed(
        self, thread_id: str, *, user_id: str | None, interrupt=None
    ) -> None:
        self._states[thread_id] = {"user_input": "上一轮", "user_id": user_id}
        if interrupt is not None:
            self._interrupts[thread_id] = (interrupt,)

    def state(self, thread_id: str) -> dict:
        return dict(self._states[thread_id])

    async def aget_state(self, config: dict) -> SimpleNamespace:
        thread_id = _thread_id(config)
        return SimpleNamespace(
            values=dict(self._states.get(thread_id, {})),
            interrupts=self._interrupts.get(thread_id, ()),
        )

    async def ainvoke(self, graph_input: dict, config: dict) -> dict:
        thread_id = _thread_id(config)
        self.calls.append({"thread_id": thread_id, "input": dict(graph_input)})
        merged = dict(self._states.get(thread_id, {}))
        merged.update(graph_input)
        merged.update(_TURN_OUT)
        self._states[thread_id] = merged
        return dict(_TURN_OUT)


@pytest_asyncio.fixture
async def graph_and_client():
    graph = _FakeGraph()
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph
    try:
        async with AsyncClient(
            transport=ASGITransport(app=fastapi_app), base_url="http://test"
        ) as client:
            yield graph, client
    finally:
        fastapi_app.dependency_overrides.pop(get_agent_graph, None)


async def _chat(client: AsyncClient, **payload) -> object:
    return await client.post(URL, json={"message": "3 号机怎么样", **payload})


# --- 新会话：user_id 写进初始 state ------------------------------------------


async def test_new_session_writes_user_id_into_state(graph_and_client) -> None:
    graph, client = graph_and_client

    response = await _chat(client, user_id="ops.alice_1@example-1")

    assert response.status_code == 200
    assert graph.calls[0]["input"]["user_id"] == "ops.alice_1@example-1"
    assert graph.calls[0]["input"]["user_input"] == "3 号机怎么样"
    assert graph.state(response.json()["thread_id"])["user_id"] == "ops.alice_1@example-1"


async def test_new_session_without_user_id_is_anonymous(graph_and_client) -> None:
    graph, client = graph_and_client

    response = await _chat(client)

    assert response.status_code == 200
    assert graph.calls[0]["input"]["user_id"] is None


async def test_response_does_not_echo_user_id(graph_and_client) -> None:
    _, client = graph_and_client

    response = await _chat(client, user_id="alice")

    assert set(response.json()) == {
        "thread_id",
        "answer",
        "answer_status",
        "errors",
        "pending_confirmation",
    }


# --- 续会话：省略继承 / 显式相同 / 显式不同 -----------------------------------


async def test_continuation_without_user_id_inherits_checkpoint(graph_and_client) -> None:
    graph, client = graph_and_client
    tid = (await _chat(client, user_id="alice")).json()["thread_id"]

    response = await _chat(client, thread_id=tid)

    assert response.status_code == 200
    assert graph.calls[1]["input"] == {"user_input": "3 号机怎么样"}, (
        "省略 user_id 时必须只传 user_input：任何 user_id 键都会覆盖 checkpoint"
    )
    assert graph.state(tid)["user_id"] == "alice"


async def test_continuation_with_explicit_same_user_id_succeeds(graph_and_client) -> None:
    graph, client = graph_and_client
    tid = (await _chat(client, user_id="alice")).json()["thread_id"]

    response = await _chat(client, thread_id=tid, user_id="alice")

    assert response.status_code == 200
    assert graph.calls[1]["input"] == {"user_input": "3 号机怎么样"}
    assert graph.state(tid)["user_id"] == "alice"


async def test_continuation_with_different_user_id_409_without_invoke(graph_and_client) -> None:
    graph, client = graph_and_client
    tid = (await _chat(client, user_id="alice")).json()["thread_id"]

    response = await _chat(client, thread_id=tid, user_id="bob")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "user_id_mismatch"
    assert len(graph.calls) == 1, "409 必须发生在图调用之前"
    assert graph.state(tid)["user_id"] == "alice", "不覆盖已存 user_id"


async def test_anonymous_session_then_explicit_user_id_409(graph_and_client) -> None:
    """stored None 与显式值同样算不同：不能靠"补个 user_id"把匿名会话认领走。"""
    graph, client = graph_and_client
    tid = (await _chat(client)).json()["thread_id"]

    response = await _chat(client, thread_id=tid, user_id="bob")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "user_id_mismatch"
    assert len(graph.calls) == 1
    assert graph.state(tid)["user_id"] is None


# --- 既有顺序不变：404 先于 user_id；pending 409 先于 user_id ------------------


async def test_unknown_thread_still_404_even_with_user_id(graph_and_client) -> None:
    graph, client = graph_and_client

    response = await _chat(client, thread_id="a" * 32, user_id="alice")

    assert response.status_code == 404
    assert graph.calls == []


async def test_pending_confirmation_takes_precedence_over_user_id_mismatch(
    graph_and_client,
) -> None:
    graph, client = graph_and_client
    tid = (await _chat(client, user_id="alice")).json()["thread_id"]
    interrupt = SimpleNamespace(
        value={
            "approval_id": "a" * 32,
            "tool": "simulated_device_control",
            "args": {"device_id": 3, "action": "stop"},
            "summary": "模拟停止 3 号机",
        }
    )
    graph.seed(tid, user_id="alice", interrupt=interrupt)

    response = await _chat(client, thread_id=tid, user_id="bob")

    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "confirmation_pending"
    assert len(graph.calls) == 1


# --- 请求体校验 ---------------------------------------------------------------


@pytest.mark.parametrize(
    "user_id",
    [
        "",  # min_length=1
        "x" * 65,  # max_length=64
        "bad id",  # 空格
        "中文",  # 非 ASCII
        "a/b",  # 非法标点
        "a:b",
    ],
)
async def test_invalid_user_id_returns_422(graph_and_client, user_id: str) -> None:
    graph, client = graph_and_client

    response = await _chat(client, user_id=user_id)

    assert response.status_code == 422
    assert graph.calls == [], "422 发生在校验阶段，不得进入图"


async def test_user_id_boundary_length_64_is_accepted(graph_and_client) -> None:
    graph, client = graph_and_client
    user_id = "a" * 64

    response = await _chat(client, user_id=user_id)

    assert response.status_code == 200
    assert graph.calls[0]["input"]["user_id"] == user_id
