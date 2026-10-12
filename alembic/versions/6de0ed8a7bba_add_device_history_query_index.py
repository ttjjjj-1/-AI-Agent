"""add device history query index

Revision ID: 6de0ed8a7bba
Revises: 257f01981ed6
Create Date: 2026-10-12 12:25:11.523784

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6de0ed8a7bba'
down_revision: Union[str, Sequence[str], None] = '257f01981ed6'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# upgrade 与 downgrade 共用同一个名字，避免只改一侧导致 drop 不到。
INDEX_NAME = "idx_device_histories_device_timestamp"

# 这里用 sa.table()/sa.column() 而不是 import app.models.DeviceHistory：
# 迁移必须长期可重放。一旦引用 Model，Model 后续改名或删列会让这个老迁移 ImportError。
_device_histories = sa.table(
    "device_histories",
    sa.column("device_id"),
    sa.column("timestamp"),
)


def upgrade() -> None:
    """Upgrade schema."""
    # 服务 app/repositories/device_history_repo.py 的两个查询形状：
    #     WHERE device_id = ?  ORDER BY timestamp DESC  [OFFSET ?] LIMIT ?
    # 已有的两个单列索引各自只能满足一半：走 device_id 要把该设备全部行取出再排序，
    # 走 timestamp 要反向扫全表逐行过滤 device_id。只有 (device_id, timestamp DESC)
    # 能让 LIMIT 提前终止——定位到该设备区段末尾，往前读 n 行就结束。
    #
    # 显式 DESC 说明：PG 的 B-tree 支持反向扫描，纯 ASC 索引同样能服务本查询
    # （planner 报 Index Scan Backward）。写 DESC 是为了与查询意图对齐、可读，
    # 不是因为不写就命中不了；混合排序方向时 DESC 才是必需的。
    #
    # 本索引刻意不写进 app/models/device_history.py 的 __table_args__：它属于数据库
    # 优化层，不是领域模型的一部分。代价是 Base.metadata 里查不到它，因此
    # `alembic check` / `--autogenerate` 会把它识别成"metadata 中不存在、应当 DROP 的
    # 多余索引"，并生成一条 drop_index 迁移 —— 那是误报，采纳前必须人工确认。
    # 同理：测试库由 create_all 建表，不会带上本索引，EXPLAIN 验证只能在迁移建出的库上做。
    op.create_index(
        INDEX_NAME,
        "device_histories",
        [_device_histories.c.device_id, _device_histories.c.timestamp.desc()],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(INDEX_NAME, table_name="device_histories")
