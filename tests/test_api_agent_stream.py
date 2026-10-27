"""Day 19：节点流 SSE 端点（POST /api/v1/agent/chat/stream）。

全桩、零真机。覆盖：
- 四种事件（intent / tool / answer / done）都出现，顺序由流保证；
- answer 事件载荷与 /chat 的五项响应同形；
- 白名单：observations / tool_inputs / 完整工具结果不得出现在任何事件里；
- R5：intent / tool 事件携带模型当时的 assistant_content；
- HITL pending 走流内事件，不返回 409。
"""

import json
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import MemorySaver

from app.agent.graph import build_agent_graph
from app.api.deps import get_agent_graph
from app.main import app as fastapi_app
from app.tools import device_tools
from tests._llm_stub import StubLLM, text, tool_calls

URL = "/api/v1/agent/chat/stream"


class _FakeSession:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSessionFactory:
    """记录建会话次数；工具真的要执行时才会被调用。"""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> _FakeSession:
        self.calls += 1
        return _FakeSession()


class _Summary:
    def __init__(self, sentinel: str) -> None:
        self._sentinel = sentinel

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        return {
            "device_id": 3,
            "status": "normal",
            "latest_temperature": 79.21,
            "latest_pressure": 2.59,
            "recent_alarm_count": 5,
            "active_work_order_count": 0,
            "sentinel": self._sentinel,
        }


def _intent_json(name: str, device_id: int | None) -> str:
    return json.dumps({"intent": name, "device_id": device_id})


def _install(script: list) -> StubLLM:
    llm = StubLLM(script)
    graph = build_agent_graph(
        llm=llm,
        session_factory=FakeSessionFactory(),
        checkpointer=MemorySaver(),
    )
    fastapi_app.dependency_overrides[get_agent_graph] = lambda: graph
    return llm


def _parse_sse(raw: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in raw.replace("\r\n", "\n").strip().split("\n\n"):
        if not block.strip():
            continue
        event: str | None = None
        data_lines: list[str] = []
        for line in block.split("\n"):
            if line.startswith("event: "):
                event = line.removeprefix("event: ")
            elif line.startswith("data: "):
                data_lines.append(line.removeprefix("data: "))
        assert event is not None, f"SSE 块缺少 event 行：{block!r}"
        events.append((event, json.loads("\n".join(data_lines))))
    return events


async def test_stream_emits_four_events_r5_content_and_whitelisted_payloads(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel = "TOOL_RESULT_SECRET_9f3"
    intent_payload = _intent_json("device_health_summary", 3)
    tool_content = "我先查一下 3 号机的健康摘要。"
    final_answer = "3 号机当前状态正常。"

    async def fake_summary(session: object, device_id: int) -> _Summary:
        return _Summary(sentinel)

    monkeypatch.setattr(
        device_tools.device_service, "get_device_health_summary", fake_summary
    )
    _install(
        [
            intent_payload,
            tool_calls(
                ("get_device_health_summary", {"device_id": 3}), content=tool_content
            ),
            text(""),
            text(final_answer),
        ]
    )

    response = await api_client.post(URL, json={"message": "3 号机怎么样"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(response.text)
    types = [event for event, _ in events]
    assert {"intent", "tool", "answer", "done"} <= set(types)

    intent_event = next(data for event, data in events if event == "intent")
    assert intent_event["intent"] == "device_health_summary"
    assert intent_event["device_id"] == 3
    # R5：意图调用时模型说的话不能丢
    assert intent_event["assistant_content"] == intent_payload

    tool_event = next(data for event, data in events if event == "tool")
    assert tool_event["tool"] == "get_device_health_summary"
    assert tool_event["status"] == "executed"
    # R5：工具选择调用时模型说的话不能丢
    assert tool_event["assistant_content"] == tool_content

    answer = next(data for event, data in events if event == "answer")
    assert set(answer) == {
        "thread_id",
        "answer",
        "answer_status",
        "errors",
        "pending_confirmation",
    }
    assert answer["answer"] == final_answer
    assert answer["answer_status"] == "ok"
    assert answer["errors"] == []
    assert answer["pending_confirmation"] is None

    done = next(data for event, data in events if event == "done")
    assert done["thread_id"] == answer["thread_id"]
    assert done["answer_status"] == "ok"

    # 白名单：内部状态与完整工具结果不得出站
    assert sentinel not in response.text
    assert "79.21" not in response.text
    for _, data in events:
        assert "observations" not in data
        assert "tool_inputs" not in data
        assert "result" not in data


async def test_stream_pending_emits_pending_event_instead_of_409(
    api_client: AsyncClient,
) -> None:
    _install(
        [
            _intent_json("device_control", 3),
            tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
        ]
    )

    response = await api_client.post(URL, json={"message": "把 3 号机停机"})

    assert response.status_code == 200
    events = _parse_sse(response.text)
    types = [event for event, _ in events]
    assert "pending_confirmation" in types
    assert "answer" not in types

    pending = next(data for event, data in events if event == "pending_confirmation")
    assert set(pending["pending_confirmation"]) == {
        "approval_id",
        "tool",
        "args",
        "summary",
    }
    assert pending["pending_confirmation"]["tool"] == "simulated_device_control"
    assert "confirmation_pending" not in response.text

    done = next(data for event, data in events if event == "done")
    assert done["thread_id"] == pending["thread_id"]
    assert done["answer_status"] == "pending_confirmation"


async def test_stream_with_existing_pending_does_not_call_graph_again(
    api_client: AsyncClient,
) -> None:
    llm = _install(
        [
            _intent_json("device_control", 3),
            tool_calls(("simulated_device_control", {"device_id": 3, "action": "stop"})),
        ]
    )

    first = await api_client.post(URL, json={"message": "把 3 号机停机"})
    first_events = _parse_sse(first.text)
    thread_id = next(data for event, data in first_events if event == "done")["thread_id"]
    calls_after_first = len(llm.requests)

    second = await api_client.post(URL, json={"message": "继续", "thread_id": thread_id})

    assert second.status_code == 200
    types = [event for event, _ in _parse_sse(second.text)]
    assert types == ["pending_confirmation", "done"]
    assert len(llm.requests) == calls_after_first, "已有 pending 时不应再调用图/模型"
