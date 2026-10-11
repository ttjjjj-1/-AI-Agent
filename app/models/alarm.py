from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.enums import AlarmSeverity


class Alarm(Base):
    __tablename__ = "alarms"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id", ondelete="CASCADE"), nullable=False, index=True)
    alarm_code: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    severity: Mapped[AlarmSeverity] = mapped_column(
        Enum(
            AlarmSeverity,
            native_enum=False,
            length=20,
            create_constraint=True,
            name="ck_alarms_severity",
        ),
        nullable=False,
    )
    message: Mapped[str] = mapped_column(String(500), nullable=False)
    triggered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    device: Mapped["Device"] = relationship(back_populates="alarms")

    def __repr__(self) -> str:
        return f"<Alarm(id={self.id}, device_id={self.device_id}, code={self.alarm_code})>"
