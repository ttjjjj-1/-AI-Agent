from datetime import datetime

from sqlalchemy import DateTime, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class UserMemory(Base):
    """用户长期偏好：按 (user_id, memory_key) 唯一保存一份用户原话。

    列仍用 JSONB（迁移不变）；Plan C 起值固定是字符串——只存用户原话/完整偏好描述，
    不再让模型拆成键值对象。
    """

    __tablename__ = "user_memory"
    __table_args__ = (
        UniqueConstraint("user_id", "memory_key", name="uq_user_memory_user_key"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    memory_key: Mapped[str] = mapped_column(String(100), nullable=False)
    memory_value: Mapped[str] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    # 更新时间由 Repository 的 upsert 显式写入，不依赖 ORM onupdate：
    # PostgreSQL 的 INSERT ... ON CONFLICT DO UPDATE 不经过 ORM 的更新钩子。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    def __repr__(self) -> str:
        return (
            f"<UserMemory(id={self.id}, user_id={self.user_id}, "
            f"key={self.memory_key})>"
        )
