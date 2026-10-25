"""Day 18：WorkOrder 只读 Tool 的契约、过滤与图内可达性。

零真机、零网络：LLM 用 `StubLLM`，数据库用测试库工厂。
"""

import json

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.graph import build_agent_graph
from app.agent.nodes import (
    EXECUTED,
    HIGH_RISK_INTENTS,
    KNOWN_INTENTS,
    READ_ONLY_INTENTS,
    TOOL_PERMISSION,
)
from app.agent.prompts import INTENT_SYSTEM_PROMPT
from app.agent.state import new_agent_state
from app.core.enums import WorkOrderStatus
from app.core.exceptions import DeviceNotFoundError
from app.schemas.work_order import WorkOrderCreate
from app.services import work_order_service
from app.tools.registry import resolve
from app.tools.work_order_tools import QueryWorkOrderParams, query_work_order
from tests import _seed
from tests._llm_stub import StubLLM, text, tool_calls
from tests.conftest import _truncate

WORK_ORDER_ITEM_KEYS = {
    "id",
    "device_id",
    "title",
    "description",
    "status",
    "priority",
    "created_at",
    "completed_at",
}


@pytest.fixture
async def work_order_db(
    test_schema: None, test_sessionmaker: async_sessionmaker[AsyncSession]
):
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _device(
    factory: async_sessionmaker[AsyncSession], code: str = "WO-T-001"
):
    async with factory() as session:
        return await _seed.add_device(session, code)


async def _order(
    factory: async_sessionmaker[AsyncSession],
    device_id: int,
    title: str,
    *,
    status: WorkOrderStatus = WorkOrderStatus.pending,
    description: str | None = None,
):
    async with factory() as session:
        return await work_order_service.create_work_order(
            session,
            WorkOrderCreate(
                device_id=device_id,
                title=title,
                description=description,
                status=status,
            ),
        )


def test_query_work_order_params_require_device_id_and_bound_limit() -> None:
    with pytest.raises(ValidationError):
        QueryWorkOrderParams.model_validate({})
    with pytest.raises(ValidationError):
        QueryWorkOrderParams.model_validate({"device_id": 0})
    with pytest.raises(ValidationError):
        QueryWorkOrderParams.model_validate({"device_id": 1, "limit": 0})
    with pytest.raises(ValidationError):
        QueryWorkOrderParams.model_validate({"device_id": 1, "limit": 51})
    with pytest.raises(ValidationError):
        QueryWorkOrderParams.model_validate({"device_id": 1, "status": "open"})

    params = QueryWorkOrderParams(device_id=1)
    assert params.status is None
    assert params.limit == 10


def test_query_work_order_is_registered_read_only_with_session_dependency() -> None:
    spec = resolve("query_work_order")
    assert spec is not None
    assert spec.risk == "low"
    assert spec.deps == ("session_factory",)
    parameters = spec.as_openai_tool()["function"]["parameters"]
    assert parameters["required"] == ["device_id"]
    assert {"device_id", "status", "limit"} <= set(parameters["properties"])


def test_work_order_query_intent_is_read_only_and_prompt_aligned() -> None:
    assert "work_order_query" in KNOWN_INTENTS
    assert "work_order_query" in READ_ONLY_INTENTS
    assert "work_order_query" not in HIGH_RISK_INTENTS
    assert "- work_order_query：" in INTENT_SYSTEM_PROMPT


async def test_query_work_order_returns_items_and_filters_status(work_order_db) -> None:
    device = await _device(work_order_db)
    other_device = await _device(work_order_db, "WO-T-OTHER")
    await _order(work_order_db, device.id, "待处理", status=WorkOrderStatus.pending)
    await _order(work_order_db, device.id, "进行中", status=WorkOrderStatus.in_progress)
    await _order(work_order_db, device.id, "已完成", status=WorkOrderStatus.completed)
    await _order(work_order_db, other_device.id, "别的设备", status=WorkOrderStatus.pending)

    all_rows = await query_work_order(device.id, session_factory=work_order_db)
    assert set(all_rows) == {"items", "returned", "has_more"}
    assert all_rows["returned"] == 3
    assert all_rows["has_more"] is False
    assert {item["status"] for item in all_rows["items"]} == {
        "pending",
        "in_progress",
        "completed",
    }
    assert all(item["device_id"] == device.id for item in all_rows["items"])
    assert all(set(item) == WORK_ORDER_ITEM_KEYS for item in all_rows["items"])

    unfinished = await query_work_order(
        device.id, status="unfinished", session_factory=work_order_db
    )
    assert unfinished["returned"] == 2
    assert {item["status"] for item in unfinished["items"]} == {
        "pending",
        "in_progress",
    }

    completed = await query_work_order(
        device.id, status="completed", session_factory=work_order_db
    )
    assert completed["returned"] == 1
    assert completed["items"][0]["status"] == "completed"


async def test_query_work_order_has_more_uses_limit_plus_one(work_order_db) -> None:
    device = await _device(work_order_db, "WO-T-002")
    for index in range(3):
        await _order(work_order_db, device.id, f"工单 {index}")

    page = await query_work_order(device.id, limit=2, session_factory=work_order_db)
    assert page["returned"] == 2
    assert page["has_more"] is True

    everything = await query_work_order(device.id, limit=10, session_factory=work_order_db)
    assert everything["returned"] == 3
    assert everything["has_more"] is False


async def test_query_work_order_truncates_description_to_200_chars(work_order_db) -> None:
    device = await _device(work_order_db, "WO-T-003")
    await _order(
        work_order_db,
        device.id,
        "长描述",
        description="描" * 250,
    )

    result = await query_work_order(device.id, session_factory=work_order_db)
    item = result["items"][0]
    assert len(item["description"]) == 200
    assert item["description"] == "描" * 200
    assert isinstance(item["created_at"], str)
    assert item["completed_at"] is None


async def test_query_work_order_fails_closed_when_device_missing(work_order_db) -> None:
    with pytest.raises(DeviceNotFoundError):
        await query_work_order(999_999, session_factory=work_order_db)


async def test_work_order_query_intent_executes_tool(work_order_db) -> None:
    device = await _device(work_order_db, "WO-T-004")
    await _order(work_order_db, device.id, "进行中的维修", status=WorkOrderStatus.in_progress)
    llm = StubLLM(
        [
            json.dumps({"intent": "work_order_query", "device_id": device.id}),
            tool_calls(
                (
                    "query_work_order",
                    {"device_id": device.id, "status": "unfinished", "limit": 10},
                )
            ),
            text(""),
            text("3 号机有 1 条进行中的工单。"),
        ]
    )

    out = await build_agent_graph(
        llm=llm, session_factory=work_order_db
    ).ainvoke(new_agent_state("3 号机有哪些未完成工单"))

    assert out["intent"] == "work_order_query"
    assert out["plan"] == [TOOL_PERMISSION]
    assert out["risk_level"] == "low"
    assert out["tool_calls"] == ["query_work_order"]
    assert out["tool_inputs"][0]["status"] == EXECUTED
    result = json.loads(out["tool_inputs"][0]["result"])
    assert result["returned"] == 1
    assert result["items"][0]["status"] == "in_progress"
    assert out["final_answer"] == "3 号机有 1 条进行中的工单。"
