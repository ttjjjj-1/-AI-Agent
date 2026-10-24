from dataclasses import asdict, replace

from app.observability.trace_store import (
    NOOP_TRACE,
    InMemoryTrace,
    TraceEvent,
    current_trace,
    use_trace,
)


def test_in_memory_trace_records_events_in_order_and_returns_copy() -> None:
    trace = InMemoryTrace()
    first = TraceEvent(type="llm_call", node="intent", latency_ms=12.5)
    second = TraceEvent(
        type="tool_gated",
        node="propose_control",
        tool="simulated_device_control",
        status="blocked",
        payload={"source": "proposal"},
    )

    trace.record(first)
    trace.record(second)

    assert trace.events == [first, second]
    trace.events.clear()
    assert len(trace.events) == 2, "events 必须返回副本，不能把内部列表交出去"


def test_noop_trace_is_default_and_discards() -> None:
    assert current_trace() is NOOP_TRACE
    NOOP_TRACE.record(TraceEvent(type="ignored"))
    assert not hasattr(NOOP_TRACE, "events")


def test_use_trace_sets_and_restores_context() -> None:
    trace = InMemoryTrace()
    assert current_trace() is NOOP_TRACE

    with use_trace(trace):
        assert current_trace() is trace
        current_trace().record(TraceEvent(type="llm_call"))

    assert current_trace() is NOOP_TRACE
    assert [event.type for event in trace.events] == ["llm_call"]


def test_trace_event_is_json_safe() -> None:
    event = TraceEvent(
        type="llm_call",
        node="analysis",
        payload={"purpose": "analysis", "model": "glm-test"},
    )
    payload = asdict(event)

    assert payload["type"] == "llm_call"
    assert payload["payload"]["purpose"] == "analysis"
    assert replace(event, status="ok").status == "ok"
