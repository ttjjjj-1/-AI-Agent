from datetime import datetime

from pydantic import BaseModel, ConfigDict


class AlarmBase(BaseModel):
    device_id: int
    alarm_code: str
    severity: str
    message: str
    triggered_at: datetime


class AlarmCreate(AlarmBase):
    resolved_at: datetime | None = None


class AlarmResponse(AlarmBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    resolved_at: datetime | None
