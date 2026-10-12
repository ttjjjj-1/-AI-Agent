from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import DeviceStatus


class DeviceBase(BaseModel):
    device_code: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=100)
    type: str = Field(min_length=1, max_length=50)
    location: str = Field(min_length=1, max_length=100)
    status: DeviceStatus = DeviceStatus.normal


class DeviceCreate(DeviceBase):
    pass


class DeviceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    type: str | None = Field(default=None, min_length=1, max_length=50)
    location: str | None = Field(default=None, min_length=1, max_length=100)
    status: DeviceStatus | None = None


class DeviceResponse(DeviceBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    updated_at: datetime


class DeviceHistoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    timestamp: datetime
    temperature: float
    pressure: float
    status: DeviceStatus


class DeviceHealthSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    device_id: int
    status: DeviceStatus
    # 设备尚无读数时为 None，不用 0.0 冒充"读数为零"。
    latest_temperature: float | None
    latest_pressure: float | None
    recent_alarm_count: int
    active_work_order_count: int


class DeviceListResponse(BaseModel):
    items: list[DeviceResponse]
    total: int
    page: int
    page_size: int
