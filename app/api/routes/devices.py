from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query

from app.api.deps import (
    DEFAULT_HISTORY_LIMIT,
    DbSession,
    HistoryLimit,
    PageParams,
    get_page_params,
)
from app.core.enums import DeviceStatus
from app.schemas.device import (
    DeviceHealthSummary,
    DeviceHistoryResponse,
    DeviceListResponse,
    DeviceResponse,
)
from app.services import device_service

router = APIRouter(prefix="/devices", tags=["devices"])


@router.get("", response_model=DeviceListResponse)
async def list_devices(
    db: DbSession,
    params: Annotated[PageParams, Depends(get_page_params)],
    status: DeviceStatus | None = Query(None),
) -> DeviceListResponse:
    total = await device_service.count_devices(db, status)
    items = await device_service.list_devices(db, skip=params.skip, limit=params.limit, status=status)
    return DeviceListResponse(items=items, total=total, page=params.page, page_size=params.page_size)


@router.get("/{device_id}", response_model=DeviceResponse)
async def get_device(db: DbSession, device_id: Annotated[int, Path(ge=1)]) -> DeviceResponse:
    device = await device_service.get_device_or_raise(db, device_id)
    return DeviceResponse.model_validate(device)


@router.get("/{device_id}/history", response_model=list[DeviceHistoryResponse])
async def get_device_history(
    db: DbSession,
    device_id: Annotated[int, Path(ge=1)],
    limit: HistoryLimit = DEFAULT_HISTORY_LIMIT,
) -> list[DeviceHistoryResponse]:
    await device_service.get_device_or_raise(db, device_id)
    histories = await device_service.get_device_history(db, device_id, skip=0, limit=limit)
    return [DeviceHistoryResponse.model_validate(h) for h in histories]


@router.get("/{device_id}/health-summary", response_model=DeviceHealthSummary)
async def get_device_health_summary(
    db: DbSession, device_id: Annotated[int, Path(ge=1)]
) -> DeviceHealthSummary:
    return await device_service.get_device_health_summary(db, device_id)
