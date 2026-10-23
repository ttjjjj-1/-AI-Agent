"""add user memory table

Revision ID: c7a4e2f91b03
Revises: 6de0ed8a7bba
Create Date: 2026-10-23

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'c7a4e2f91b03'
down_revision: Union[str, Sequence[str], None] = '6de0ed8a7bba'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ix_user_memory_user_id"
UNIQUE_CONSTRAINT_NAME = "uq_user_memory_user_key"


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        "user_memory",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("user_id", sa.String(length=64), nullable=False),
        sa.Column("memory_key", sa.String(length=100), nullable=False),
        sa.Column(
            "memory_value",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "memory_key", name=UNIQUE_CONSTRAINT_NAME
        ),
    )
    op.create_index(INDEX_NAME, "user_memory", ["user_id"], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(INDEX_NAME, table_name="user_memory")
    op.drop_table("user_memory")
