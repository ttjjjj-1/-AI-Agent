"""add enum check constraints and server defaults

Revision ID: 257f01981ed6
Revises: ff2fe8269d05
Create Date: 2026-10-11 16:10:17.585045

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '257f01981ed6'
down_revision: Union[str, Sequence[str], None] = 'ff2fe8269d05'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("ALTER TABLE devices ALTER COLUMN status SET DEFAULT 'normal'")
    op.execute("ALTER TABLE device_histories ALTER COLUMN status SET DEFAULT 'normal'")
    op.execute("ALTER TABLE work_orders ALTER COLUMN status SET DEFAULT 'pending'")
    op.execute("ALTER TABLE work_orders ALTER COLUMN priority SET DEFAULT 'medium'")

    op.create_check_constraint(
        "ck_devices_status", "devices", "status IN ('normal', 'warning', 'fault')"
    )
    op.create_check_constraint(
        "ck_device_histories_status", "device_histories", "status IN ('normal', 'warning', 'fault')"
    )
    op.create_check_constraint(
        "ck_alarms_severity", "alarms", "severity IN ('low', 'medium', 'high', 'critical')"
    )
    op.create_check_constraint(
        "ck_work_orders_status", "work_orders", "status IN ('pending', 'in_progress', 'completed')"
    )
    op.create_check_constraint(
        "ck_work_orders_priority", "work_orders", "priority IN ('low', 'medium', 'high', 'critical')"
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("ck_work_orders_priority", "work_orders", type_="check")
    op.drop_constraint("ck_work_orders_status", "work_orders", type_="check")
    op.drop_constraint("ck_alarms_severity", "alarms", type_="check")
    op.drop_constraint("ck_device_histories_status", "device_histories", type_="check")
    op.drop_constraint("ck_devices_status", "devices", type_="check")

    op.execute("ALTER TABLE work_orders ALTER COLUMN priority DROP DEFAULT")
    op.execute("ALTER TABLE work_orders ALTER COLUMN status DROP DEFAULT")
    op.execute("ALTER TABLE device_histories ALTER COLUMN status DROP DEFAULT")
    op.execute("ALTER TABLE devices ALTER COLUMN status DROP DEFAULT")
