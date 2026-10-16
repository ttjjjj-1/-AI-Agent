"""工具注册表：Agent「能执行什么」的唯一来源。

Day 5 的 `TOOL_BY_STEP` 已删除。授权清单只能有一处——两份并行维护迟早漂移，
而漂移的方向必然是"新工具加进了执行表、忘了加进校验/风险表"。
"""

from collections.abc import Awaitable, Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.tools.device_tools import (
    DeviceCodeParams,
    DeviceIdParams,
    get_device_by_code_tool,
    get_device_health_summary_tool,
    get_device_profile_tool,
)

Risk = Literal["low", "high"]


class ToolSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str
    params_model: type[BaseModel]
    fn: Callable[..., Awaitable[dict[str, Any]]]
    risk: Risk = "low"

    def as_openai_tool(self) -> dict[str, Any]:
        """生成 OpenAI-compatible 的 tools 元素。

        parameters 由 params_model 自动导出，不手写第二份 JSON Schema：手写的
        schema 与真实校验规则之间一定会出现漂移，而漂移的后果是模型给参数、
        Pydantic 拒收，来回白烧几轮调用。

        必须剥掉顶层 description/title：model_json_schema() 会把**类的 docstring**
        放进 description，而类 docstring 是写给人看的内部说明（含设计取舍、历史
        决定），发给模型既占上下文又可能误导它。工具该说什么由上面的 description 管。
        """
        parameters = self.params_model.model_json_schema()
        parameters.pop("description", None)
        parameters.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }


TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="get_device_health_summary",
        description=(
            "按数字设备 ID 查询健康摘要：运行状态、最新温度与压力、近 30 天告警数、"
            "未完成工单数。只读操作。"
        ),
        params_model=DeviceIdParams,
        fn=get_device_health_summary_tool,
    ),
    ToolSpec(
        name="get_device_by_code",
        description=(
            "按设备编号（形如 A-007）定位设备，返回它的数字 device_id 与名称、类型、"
            "位置、状态。只读操作。需要 device_id 的工具应先调用本工具换取 ID。"
        ),
        params_model=DeviceCodeParams,
        fn=get_device_by_code_tool,
    ),
    ToolSpec(
        name="get_device_profile",
        description=(
            "按数字设备 ID 查询设备档案：编号、名称、类型、位置、状态、建档与更新时间。"
            "只读操作。用户只给了数字 ID 而需要名称/类型/位置时用本工具，"
            "不要用猜出来的编号去绕。"
        ),
        params_model=DeviceIdParams,
        fn=get_device_profile_tool,
    ),
)

_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}

TOOL_SCHEMAS: list[dict[str, Any]] = [spec.as_openai_tool() for spec in TOOL_SPECS]


def resolve(name: str) -> ToolSpec | None:
    """授权判定的唯一入口：返回 None 表示这个名字根本不许执行。"""
    return _BY_NAME.get(name)
