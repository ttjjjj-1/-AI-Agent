from datetime import datetime

from sqlalchemy import Float, DateTime, ForeignKey, String, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class DeviceHistory(Base):
    __tablename__ = "device_histories"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    temperature: Mapped[float] = mapped_column(Float, nullable=False)
    pressure: Mapped[float] = mapped_column(Float, nullable=False)
    vibration: Mapped[float] = mapped_column(Float, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="normal")

    device: Mapped["Device"] = relationship(back_populates="histories")

    def __repr__(self) -> str:
        return f"<DeviceHistory(id={self.id}, device_id={self.device_id}, timestamp={self.timestamp})>"
