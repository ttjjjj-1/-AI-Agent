from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.enums import Priority, WorkOrderStatus


class WorkOrder(Base):
    __tablename__ = "work_orders"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[WorkOrderStatus] = mapped_column(
        Enum(
            WorkOrderStatus,
            native_enum=False,
            length=20,
            create_constraint=True,
            name="ck_work_orders_status",
        ),
        nullable=False,
        default=WorkOrderStatus.pending,
        server_default=WorkOrderStatus.pending.value,
    )
    priority: Mapped[Priority] = mapped_column(
        Enum(
            Priority,
            native_enum=False,
            length=20,
            create_constraint=True,
            name="ck_work_orders_priority",
        ),
        nullable=False,
        default=Priority.medium,
        server_default=Priority.medium.value,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    device: Mapped["Device"] = relationship(back_populates="work_orders")

    def __repr__(self) -> str:
        return f"<WorkOrder(id={self.id}, device_id={self.device_id}, title={self.title})>"
