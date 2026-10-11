"""领域枚举：设备状态、告警等级、工单状态与优先级。

统一取值定义，供 Pydantic 校验、SQLAlchemy 列类型与业务代码复用。
取值与现有模拟数据逐字一致，禁止在业务代码中散落魔法字符串。
"""

from enum import Enum


class DeviceStatus(str, Enum):
    normal = "normal"
    warning = "warning"
    fault = "fault"


class AlarmSeverity(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"


class WorkOrderStatus(str, Enum):
    pending = "pending"
    in_progress = "in_progress"
    completed = "completed"


class Priority(str, Enum):
    low = "low"
    medium = "medium"
    high = "high"
    critical = "critical"
