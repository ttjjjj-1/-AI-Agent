"""设备查询 API 端点测试（HTTP 层）。

全部走 api_client：get_db 被覆盖为测试库连接，且每个用例前清空四张表，
因此 total / 计数可以做精确断言，不受 init_data 随机播种与跨用例残留影响。
"""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.enums import DeviceStatus, WorkOrderStatus
from tests import _seed

DEVICE_KEYS = {"id", "device_code", "name", "type", "location", "status", "created_at", "updated_at"}


async def test_get_device_success(api_client: AsyncClient, api_db: AsyncSession) -> None:
    device = await _seed.add_device(api_db, "API-001", DeviceStatus.fault)

    response = await api_client.get(f"/api/v1/devices/{device.id}")

    assert response.status_code == 200
    body = response.json()
    assert set(body) == DEVICE_KEYS
    assert body["id"] == device.id
    assert body["device_code"] == "API-001"
    assert body["status"] == "fault"


async def test_get_device_not_found_returns_404(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/v1/devices/999999")

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found: 999999"}


async def test_get_device_non_positive_id_returns_422(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/v1/devices/0")).status_code == 422
    assert (await api_client.get("/api/v1/devices/-1")).status_code == 422


async def test_list_devices_pagination_envelope(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    devices = [await _seed.add_device(api_db, f"P-{i:03d}") for i in range(1, 6)]

    body = (await api_client.get("/api/v1/devices?page=1&page_size=2")).json()

    assert body["total"] == 5
    assert body["page"] == 1
    assert body["page_size"] == 2
    assert len(body["items"]) == 2
    assert [x["id"] for x in body["items"]] == sorted(d.id for d in devices)[:2]


async def test_list_devices_ordered_by_id_across_pages(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    devices = [await _seed.add_device(api_db, f"O-{i:03d}") for i in range(1, 6)]

    first = [x["id"] for x in (await api_client.get("/api/v1/devices?page=1&page_size=2")).json()["items"]]
    second = [x["id"] for x in (await api_client.get("/api/v1/devices?page=2&page_size=2")).json()["items"]]

    assert first + second == sorted(d.id for d in devices)[:4]
    assert not set(first) & set(second)


async def test_list_devices_page_beyond_last_returns_empty(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    for i in range(1, 6):
        await _seed.add_device(api_db, f"B-{i:03d}")

    # 5 条 / page_size 2 = 3 页，第 3 页仍有 1 条，第 4 页才是空页。
    third = (await api_client.get("/api/v1/devices?page=3&page_size=2")).json()
    fourth = (await api_client.get("/api/v1/devices?page=4&page_size=2")).json()

    assert len(third["items"]) == 1 and third["total"] == 5
    assert fourth["items"] == [] and fourth["total"] == 5


async def test_list_devices_empty_database(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/v1/devices")

    assert response.status_code == 200
    assert response.json() == {"items": [], "total": 0, "page": 1, "page_size": 20}


@pytest.mark.parametrize("query", ["page=0", "page=-1", "page_size=0", "page_size=101"])
async def test_list_devices_invalid_pagination_returns_422(
    api_client: AsyncClient, query: str
) -> None:
    assert (await api_client.get(f"/api/v1/devices?{query}")).status_code == 422


async def test_list_devices_invalid_status_returns_422(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/v1/devices?status=bogus")).status_code == 422


async def test_list_devices_filters_by_status(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    await _seed.add_device(api_db, "F-001", DeviceStatus.fault)
    await _seed.add_device(api_db, "N-001", DeviceStatus.normal)
    await _seed.add_device(api_db, "F-002", DeviceStatus.fault)

    body = (await api_client.get("/api/v1/devices?status=fault")).json()

    assert body["total"] == 2
    assert len(body["items"]) == 2
    assert all(x["status"] == "fault" for x in body["items"])


async def test_device_history_ordered_by_timestamp_desc(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    device = await _seed.add_device(api_db, "H-001")
    await _seed.add_history(api_db, device.id, hours_ago=2, temperature=10.0, pressure=1.0)
    await _seed.add_history(api_db, device.id, hours_ago=0, temperature=99.5, pressure=9.25)
    await _seed.add_history(api_db, device.id, hours_ago=1, temperature=50.0, pressure=5.0)

    items = (await api_client.get(f"/api/v1/devices/{device.id}/history?limit=10")).json()

    assert len(items) == 3
    timestamps = [x["timestamp"] for x in items]
    assert timestamps == sorted(timestamps, reverse=True)
    assert set(items[0]) == {"timestamp", "temperature", "pressure", "status"}
    assert items[0]["temperature"] == 99.5
    assert items[0]["pressure"] == 9.25


async def test_device_history_limit_returns_newest_only(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    device = await _seed.add_device(api_db, "H-002")
    for hours in (3, 2, 1, 0):
        await _seed.add_history(api_db, device.id, hours_ago=hours, temperature=float(hours))

    items = (await api_client.get(f"/api/v1/devices/{device.id}/history?limit=2")).json()

    assert [x["temperature"] for x in items] == [0.0, 1.0]


@pytest.mark.parametrize("query", ["limit=0", "limit=501", "limit=-1"])
async def test_device_history_invalid_limit_returns_422(
    api_client: AsyncClient, api_db: AsyncSession, query: str
) -> None:
    device = await _seed.add_device(api_db, "H-003")

    assert (await api_client.get(f"/api/v1/devices/{device.id}/history?{query}")).status_code == 422


async def test_device_history_unknown_device_returns_404(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/v1/devices/999999/history")).status_code == 404


async def test_device_history_without_rows_returns_empty_list(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    device = await _seed.add_device(api_db, "H-004")

    assert (await api_client.get(f"/api/v1/devices/{device.id}/history")).json() == []


async def test_health_summary_endpoint(api_client: AsyncClient, api_db: AsyncSession) -> None:
    device = await _seed.add_device(api_db, "HS-001", DeviceStatus.fault)
    await _seed.add_history(api_db, device.id, hours_ago=1, temperature=10.0, pressure=1.0)
    await _seed.add_history(api_db, device.id, hours_ago=0, temperature=99.5, pressure=9.25)
    await _seed.add_alarm(api_db, device.id, "A-RECENT", days_ago=1)
    await _seed.add_alarm(api_db, device.id, "A-STALE", days_ago=31)
    await _seed.add_work_order(api_db, device.id, "wo pending", WorkOrderStatus.pending)
    await _seed.add_work_order(api_db, device.id, "wo in progress", WorkOrderStatus.in_progress)
    await _seed.add_work_order(api_db, device.id, "wo completed", WorkOrderStatus.completed)

    body = (await api_client.get(f"/api/v1/devices/{device.id}/health-summary")).json()

    assert body == {
        "device_id": device.id,
        "status": "fault",
        "latest_temperature": 99.5,
        "latest_pressure": 9.25,
        "recent_alarm_count": 1,
        "active_work_order_count": 2,
    }


async def test_health_summary_without_history_returns_null(
    api_client: AsyncClient, api_db: AsyncSession
) -> None:
    device = await _seed.add_device(api_db, "HS-002")

    body = (await api_client.get(f"/api/v1/devices/{device.id}/health-summary")).json()

    assert body["latest_temperature"] is None
    assert body["latest_pressure"] is None
    assert body["recent_alarm_count"] == 0
    assert body["active_work_order_count"] == 0


async def test_health_summary_unknown_device_returns_404(api_client: AsyncClient) -> None:
    response = await api_client.get("/api/v1/devices/999999/health-summary")

    assert response.status_code == 404
    assert response.json() == {"detail": "Device not found: 999999"}
