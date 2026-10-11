from datetime import datetime

from sqlalchemy import DateTime, Enum, Float, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.enums import DeviceStatus


class DeviceHistory(Base):
    __tablename__ = "device_histories"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    temperature: Mapped[float] = mapped_column(Float, nullable=False)
    pressure: Mapped[float] = mapped_column(Float, nullable=False)
    vibration: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[DeviceStatus] = mapped_column(
        Enum(
            DeviceStatus,
            native_enum=False,
            length=20,
            create_constraint=True,
            name="ck_device_histories_status",
        ),
        nullable=False,
        default=DeviceStatus.normal,
        server_default=DeviceStatus.normal.value,
    )

    device: Mapped["Device"] = relationship(back_populates="histories")

    def __repr__(self) -> str:
        return f"<DeviceHistory(id={self.id}, device_id={self.device_id}, timestamp={self.timestamp})>"
