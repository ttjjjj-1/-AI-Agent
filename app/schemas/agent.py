"""Agent HTTP 端点的请求 / 响应契约。

chat 的字段与判据见 docs/http-endpoint-design.md（Q1 – Q6）；Day 13 的
pending_confirmation / confirm / cancel 见 docs/hitl-design.md。这里只做
Pydantic 表达，不承载任何业务判断。
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# thread_id 只能服务端颁发（uuid4().hex，32 字符，天然合规）；上限 64 兼容手抄/调试。
THREAD_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

# 消息上限的目的：防误用、控 token——不是安全控制（prompt 边界另有其他机制）。
MAX_MESSAGE_LENGTH = 2000


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH)
    # 不带 = 开新会话；带 = 续用该会话。语义见 design Q2（ID 只能由服务端颁发）。
    thread_id: str | None = Field(default=None, pattern=THREAD_ID_PATTERN)
    # Day 14：会话级用户标识，客户端自报、未鉴权（G-13）。长度 64 与 user_memory.user_id
    # 列宽一致；字符集只防误用（日志/键空间噪声），不是安全边界。None = 匿名。
    user_id: str | None = Field(
        default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$"
    )


class PendingConfirmation(BaseModel):
    """待人工确认的那一条调用；只暴露人需要看的字段，不暴露内部 checkpoint。"""

    approval_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    tool: str = Field(min_length=1, max_length=64)
    args: dict[str, Any]
    summary: str = Field(min_length=1, max_length=500)


class AgentChatResponse(BaseModel):
    thread_id: str
    answer: str | None
    # "本轮产物能不能直接用"（展示语义）：errors 空且 answer 非空 → ok。
    # pending_confirmation = 本轮暂停在人工确认，不是失败。
    # 与 history 的 history_status（记忆语义：本轮有没有失败记录）刻意不同名、
    # 不同判据——同名会让两个判据长得一样（Q6 裁定 B）。
    answer_status: Literal["ok", "failed", "pending_confirmation"]
    errors: list[str]
    pending_confirmation: PendingConfirmation | None = None


class AgentConfirmRequest(BaseModel):
    """确认/拒绝一条待确认调用；thread_id 今天就是批准凭据（见设计 §10）。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(pattern=THREAD_ID_PATTERN)
    approval_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    approved: bool
    operator: str | None = Field(default=None, max_length=64)
    comment: str | None = Field(default=None, max_length=500)


class AgentCancelRequest(BaseModel):
    """显式取消（N-7 选 B）：语义上与拒绝共用 resume，只是决定值不同。"""

    model_config = ConfigDict(extra="forbid")

    thread_id: str = Field(pattern=THREAD_ID_PATTERN)
    approval_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    reason: str | None = Field(default=None, max_length=500)
