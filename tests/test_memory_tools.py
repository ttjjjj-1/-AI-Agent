"""C 线：长期记忆 Tool 的参数契约、身份注入与匿名 no-op。

三条守卫各防什么：

- **A 参数契约**：`user_id` 不在 `params_model` 里。模型只能给 key/value，
  身份由 executor 从 `AgentState.user_id` 经 `deps` 注入，模型无法伪造。
- **B 匿名 no-op**：`user_id` 为空时**先判断、后建会话**。反过来的话，匿名用户的
  每一轮偏好问题都会白开一个数据库连接，且很容易演变成"匿名共享桶"。
- **C 返回契约**：只返回 JSON 安全 dict，不透出 ORM；`updated_at` 必须是 ISO-8601。

非匿名路径用 service 桩（monkeypatch）覆盖：Tool 的职责是转发参数与转换形状，
落库语义归 A 线的 `tests/test_memory_service.py`。这样本文件零数据库依赖。
"""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import pytest
import pytest_asyncio
from pydantic import ValidationError

from app.agent.graph import build_agent_graph
from app.agent.nodes import _task_brief, make_turn_start_node
from app.agent.state import new_agent_state
from app.services import memory_service
from app.tools import memory_tools
from app.tools.memory_tools import (
    RecallPreferenceParams,
    RememberPreferenceParams,
    recall_preference_tool,
    remember_preference_tool,
)
from app.tools.registry import resolve
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

FIXED_UPDATED_AT = datetime(2026, 10, 23, 8, 30, tzinfo=timezone.utc)


@dataclass
class _Memory:
    """只模仿 Service 返回对象的三个字段，不 import ORM（Tool 也不该依赖 ORM 类型）。"""

    memory_key: str
    memory_value: str
    updated_at: datetime


class _SessionCtx:
    def __init__(self, factory: "RecordingSessionFactory") -> None:
        self._factory = factory

    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        self._factory.closed += 1
        return False


class RecordingSessionFactory:
    """记录建了几个会话、关了没有。"""

    def __init__(self) -> None:
        self.created = 0
        self.closed = 0

    def __call__(self) -> _SessionCtx:
        self.created += 1
        return _SessionCtx(self)


class ForbiddenSessionFactory:
    """匿名路径一旦建会话就直接炸——"先判断 user_id 再 session_factory()"靠它作证。"""

    def __call__(self) -> Any:
        raise AssertionError("匿名用户不应创建数据库会话")


# ------------------------------------------------------------------ A：参数契约


def _properties(name: str) -> dict[str, Any]:
    spec = resolve(name)
    assert spec is not None, f"{name} 必须注册进唯一授权源"
    return spec.as_openai_tool()["function"]["parameters"]["properties"]


def test_remember_模型可见参数只有_value() -> None:
    assert set(_properties("remember_preference")) == {"value"}


def test_recall_没有模型可见参数() -> None:
    assert _properties("recall_preference") == {}


def test_两个工具的_schema_里都没有_user_id() -> None:
    """身份走 deps 注入；模型能看见 user_id 就等于给了它伪造别人的入口。"""
    for name in ("remember_preference", "recall_preference"):
        spec = resolve(name)
        assert spec is not None
        properties = spec.as_openai_tool()["function"]["parameters"].get("properties", {})
        assert "user_id" not in properties
        assert "user_id" not in spec.params_model.model_json_schema().get("properties", {})


def test_模型硬塞_user_id_会被参数校验拒掉() -> None:
    with pytest.raises(ValidationError):
        RememberPreferenceParams.model_validate(
            {"value": "温度用摄氏度", "user_id": "someone_else"}
        )
    with pytest.raises(ValidationError):
        RecallPreferenceParams.model_validate({"user_id": "someone_else"})


def test_两个工具都不接受_key() -> None:
    """方案 A：key 由服务端生成，模型连 key 这个字段都不该有。"""
    with pytest.raises(ValidationError):
        RememberPreferenceParams.model_validate({"key": "preferred_unit", "value": "摄氏度"})
    with pytest.raises(ValidationError):
        RecallPreferenceParams.model_validate({"key": "preferred_unit"})


def test_remember_的_value_必须是字符串() -> None:
    """方案 C：只存用户原话，模型不能把偏好压成键值对象。"""
    with pytest.raises(ValidationError):
        RememberPreferenceParams.model_validate({"value": {"temperature": "C"}})
    assert RememberPreferenceParams.model_validate(
        {"value": "以后汇报先报温度、再报压力"}
    ).value == "以后汇报先报温度、再报压力"


def test_recall_是无参数模型() -> None:
    assert set(RecallPreferenceParams.model_fields) == set()


# ------------------------------------------------------------------ B：注册表


def test_两个记忆工具都是_low_risk_并声明了_user_id_依赖() -> None:
    for name in ("remember_preference", "recall_preference"):
        spec = resolve(name)
        assert spec is not None, f"{name} 必须注册进唯一授权源"
        assert spec.risk == "low", "记忆工具不参与高风险闸门（G-14），写成 high 会撞人工确认"
        assert spec.deps == ("session_factory", "user_id")


# ------------------------------------------------------------------ C：匿名 no-op


@pytest.mark.parametrize("user_id", [None, ""])
async def test_匿名_remember_不建会话_不落库(user_id: str | None) -> None:
    out = await remember_preference_tool(
        value="温度用摄氏度",
        session_factory=ForbiddenSessionFactory(),
        user_id=user_id,
    )

    assert out == {"stored": False, "reason": "anonymous_user"}


@pytest.mark.parametrize("user_id", [None, ""])
async def test_匿名_recall_不建会话_返回空列表(user_id: str | None) -> None:
    out = await recall_preference_tool(
        session_factory=ForbiddenSessionFactory(),
        user_id=user_id,
    )

    assert out == {"memories": [], "count": 0, "reason": "anonymous_user"}


# ------------------------------------------------------------------ D：非匿名转发


@pytest.fixture
def service_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    async def fake_remember(
        db: Any, user_id: str, key: str, value: str
    ) -> _Memory:
        calls.append(("remember", user_id, key, value, db))
        return _Memory(memory_key=key, memory_value=value, updated_at=FIXED_UPDATED_AT)

    async def fake_recall(db: Any, user_id: str, key: str | None = None) -> list[_Memory]:
        calls.append(("recall", user_id, key, db))
        return [
            _Memory("preferred_unit", "温度用摄氏度", FIXED_UPDATED_AT),
            _Memory("shift", "早班 08:00 开始", FIXED_UPDATED_AT),
        ]

    monkeypatch.setattr(memory_tools.memory_service, "remember_preference", fake_remember)
    monkeypatch.setattr(memory_tools.memory_service, "recall_preference", fake_recall)
    return calls


async def test_非匿名_remember_用注入的_user_id_调_service(
    service_calls: list[tuple[Any, ...]],
) -> None:
    factory = RecordingSessionFactory()

    out = await remember_preference_tool(
        value="温度用摄氏度",
        session_factory=factory,
        user_id="alice",
    )

    kind, user_id, key, value, _db = service_calls[0]
    assert kind == "remember"
    assert user_id == "alice"
    assert isinstance(key, str) and key, "服务端必须生成非空 key"
    assert value == "温度用摄氏度"
    assert factory.created == 1, "非匿名路径必须恰好建一个会话"
    assert factory.closed == 1, "会话必须在 async with 退出时关闭"
    assert out == {"stored": True, "key": key}
    json.dumps(out)  # 必须是 JSON 安全的


async def test_非匿名_recall_不传_key_直接读全部(
    service_calls: list[tuple[Any, ...]],
) -> None:
    factory = RecordingSessionFactory()

    out = await recall_preference_tool(
        session_factory=factory,
        user_id="alice",
    )

    kind, user_id, key, _db = service_calls[0]
    assert (kind, user_id, key) == ("recall", "alice", None)
    assert factory.created == 1
    assert factory.closed == 1
    assert out["count"] == 2
    assert out["memories"][0] == {
        "key": "preferred_unit",
        "value": "温度用摄氏度",
        "updated_at": "2026-10-23T08:30:00+00:00",
    }
    assert out["memories"][1]["key"] == "shift"
    json.dumps(out)


async def test_recall_不传_key_时读全部(
    service_calls: list[tuple[Any, ...]],
) -> None:
    await recall_preference_tool(
        session_factory=RecordingSessionFactory(),
        user_id="alice",
    )

    kind, user_id, key, _db = service_calls[0]
    assert (kind, user_id, key) == ("recall", "alice", None)


async def test_recall_空结果不带_anonymous_原因(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """匿名与"确实没存过"必须可区分：前者带 reason，后者只是空列表。"""

    async def empty_recall(db: Any, user_id: str, key: str | None = None) -> list[Any]:
        return []

    monkeypatch.setattr(memory_tools.memory_service, "recall_preference", empty_recall)

    out = await recall_preference_tool(
        session_factory=RecordingSessionFactory(),
        user_id="alice",
    )

    assert out == {"memories": [], "count": 0}


async def test_返回条目只有三个字段_不透出_ORM(service_calls: list[tuple[Any, ...]]) -> None:
    out = await recall_preference_tool(
        session_factory=RecordingSessionFactory(),
        user_id="alice",
    )

    for item in out["memories"]:
        assert set(item) == {"key", "value", "updated_at"}
        assert isinstance(item["updated_at"], str)


# ------------------------------------------------------------------ E：失败不留假成功


@pytest_asyncio.fixture
async def memory_db(test_schema, test_sessionmaker):
    """真实测试库：只给"图 → executor → deps → Tool → Service"这条集成链用。"""
    await _truncate(test_sessionmaker)
    try:
        yield test_sessionmaker
    finally:
        await _truncate(test_sessionmaker)


async def test_graph_injects_state_user_id_into_memory_tool(memory_db) -> None:
    """合并级取证：模型参数没有 user_id，executor 从 AgentState 注入它并落库。

    这条不是 C 线的 Tool 单测，而是 A+B+C 合并后的链路测试；没有它，"deps 注入"
    就只是一句设计，模型与数据库之间没有行为证据。
    """
    llm = StubLLM(
        [
            json.dumps({"intent": "device_health_summary", "device_id": None}),
            tool_calls(
                (
                    "remember_preference",
                    {"value": "以后汇报先写运维简报"},
                )
            ),
            text(""),
            text("已记住你的汇报偏好。"),
        ]
    )
    graph = build_agent_graph(llm=llm, session_factory=memory_db)

    out = await graph.ainvoke(
        new_agent_state("记住我的汇报偏好", user_id="u-int")
    )

    assert out["user_id"] == "u-int"
    assert out["tool_calls"] == ["remember_preference"]
    assert out["tool_inputs"][0]["status"] == "executed"
    async with memory_db() as session:
        memories = await memory_service.recall_preference(session, "u-int")
    assert len(memories) == 1
    assert memories[0].memory_key, "服务端必须生成非空 key"
    assert len(memories[0].memory_key) == 32
    assert memories[0].memory_value == "以后汇报先写运维简报"


async def test_service_抛错时向外抛_由_executor_记_FAILED(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool 不吞异常：吞掉再返回 {"stored": false} 会让"数据库坏了"看起来像"匿名"。"""

    async def boom(db: Any, user_id: str, key: str, value: str) -> Any:
        raise RuntimeError("database down")

    monkeypatch.setattr(memory_tools.memory_service, "remember_preference", boom)

    with pytest.raises(RuntimeError):
        await remember_preference_tool(
            value="温度用摄氏度",
            session_factory=RecordingSessionFactory(),
            user_id="alice",
        )


# ------------------------------------------------ F：Plan C 自动召回（turn_start）


async def test_turn_start_按_user_id_刷新长期记忆() -> None:
    seen: list[str] = []

    async def recall(user_id: str) -> list[dict[str, Any]]:
        seen.append(user_id)
        return [
            {
                "key": "server-key",
                "value": "以后汇报先报温度、再报压力",
                "updated_at": "2026-10-23T08:30:00+00:00",
            }
        ]

    out = await make_turn_start_node(recall)(
        new_agent_state("按我的偏好汇报", user_id="alice")
    )

    assert seen == ["alice"], "turn_start 必须用会话 user_id 调召回"
    assert out["long_term_memory"][0]["value"] == "以后汇报先报温度、再报压力"


async def test_turn_start_匿名不走召回() -> None:
    async def recall(user_id: str) -> list[dict[str, Any]]:
        raise AssertionError("匿名用户不应触发长期记忆召回")

    out = await make_turn_start_node(recall)(new_agent_state("按我的偏好汇报"))

    assert out["long_term_memory"] == []


async def test_turn_start_召回失败时_fail_open_为空() -> None:
    """记忆不是主流程硬依赖：读取失败按"没有记忆"继续，不拖垮整轮。"""

    async def recall(user_id: str) -> list[dict[str, Any]]:
        raise RuntimeError("database down")

    out = await make_turn_start_node(recall)(
        new_agent_state("看健康", user_id="alice")
    )

    assert out["long_term_memory"] == []


def test_task_brief_带长期记忆() -> None:
    memory = [{"key": "k", "value": "先报温度", "updated_at": None}]
    brief = json.loads(
        _task_brief(new_agent_state("看健康") | {"long_term_memory": memory})
    )

    assert brief["long_term_memory"] == memory


async def test_graph_自动召回并注入_analysis(memory_db) -> None:
    """Plan C 的合并级证据：不用 recall Tool，第二段也能在 analysis 输入里看到偏好。"""
    async with memory_db() as session:
        await memory_service.remember_preference(
            session, "u-auto", "server-key", "以后汇报先报温度、再报压力"
        )
    llm = StubLLM(
        [
            json.dumps({"intent": "unknown", "device_id": None}),
            text("按您的偏好，先报温度、再报压力。"),
        ]
    )
    graph = build_agent_graph(llm=llm, session_factory=memory_db)

    out = await graph.ainvoke(
        new_agent_state("按我的偏好汇报", user_id="u-auto")
    )

    assert out["long_term_memory"][0]["value"] == "以后汇报先报温度、再报压力"
    facts = json.loads(llm.requests[1]["messages"][-1]["content"])
    assert facts["long_term_memory"][0]["value"] == "以后汇报先报温度、再报压力", (
        "自动召回必须进入 analysis 的结构化输入，而不是只留在 State 里"
    )
