from datetime import datetime

from pydantic import BaseModel, ConfigDict


class WorkOrderBase(BaseModel):
    device_id: int
    title: str
    description: str | None = None
    status: str = "pending"
    priority: str = "medium"


class WorkOrderCreate(WorkOrderBase):
    pass


class WorkOrderUpdate(BaseModel):
    title: str | None = None
    description: str | None = None
    status: str | None = None
    priority: str | None = None
    completed_at: datetime | None = None


class WorkOrderResponse(WorkOrderBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    completed_at: datetime | None
