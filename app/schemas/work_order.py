from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.core.enums import Priority, WorkOrderStatus


class WorkOrderBase(BaseModel):
    device_id: int
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    status: WorkOrderStatus = WorkOrderStatus.pending
    priority: Priority = Priority.medium


class WorkOrderCreate(WorkOrderBase):
    pass


class WorkOrderUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    status: WorkOrderStatus | None = None
    priority: Priority | None = None
    completed_at: datetime | None = None


class WorkOrderResponse(WorkOrderBase):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    completed_at: datetime | None
