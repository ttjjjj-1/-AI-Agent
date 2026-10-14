"""领域异常：由 Service 层抛出，API 异常处理器负责翻译成 HTTP 响应。"""

from __future__ import annotations


class NotFoundError(Exception):
    def __init__(self, resource: str, identifier: object) -> None:
        self.resource = resource
        self.identifier = identifier
        super().__init__(f"{resource} not found: {identifier}")


class DeviceNotFoundError(NotFoundError):
    def __init__(self, device_id: int) -> None:
        super().__init__("Device", device_id)


class DeviceCodeNotFoundError(NotFoundError):
    """按设备编号（device_code）查询失败。

    单独一个类而不是复用 DeviceNotFoundError：后者会打出 "Device not found: A-007"，
    把编号显示成 id，排查时会误导。继承 NotFoundError 即可被既有的 404 处理器接住。
    """

    def __init__(self, device_code: str) -> None:
        super().__init__("Device by code", device_code)
