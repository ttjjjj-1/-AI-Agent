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
