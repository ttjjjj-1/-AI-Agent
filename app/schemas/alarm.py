from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import AlarmSeverity


class AlarmBase(BaseModel):
    device_id: int
    alarm_code: str = Field(min_length=1, max_length=50)
    severity: AlarmSeverity
    message: str = Field(min_length=1, max_length=500)
    triggered_at: datetime


class AlarmCreate(AlarmBase):
    resolved_at: datetime | None = None


class AlarmResponse(AlarmBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    resolved_at: datetime | None
