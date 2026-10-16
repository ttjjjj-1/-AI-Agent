"""Agent HTTP 端点的请求 / 响应契约。

字段与判据的定义见 docs/http-endpoint-design.md（Q1 – Q6）；这里只做 Pydantic 表达，
不承载任何业务判断。
"""

from typing import Literal

from pydantic import BaseModel, Field

# thread_id 只能服务端颁发（uuid4().hex，32 字符，天然合规）；上限 64 兼容手抄/调试。
THREAD_ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"

# 消息上限的目的：防误用、控 token——不是安全控制（prompt 边界另有其他机制）。
MAX_MESSAGE_LENGTH = 2000


class AgentChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_LENGTH)
    # 不带 = 开新会话；带 = 续用该会话。语义见 design Q2（ID 只能由服务端颁发）。
    thread_id: str | None = Field(default=None, pattern=THREAD_ID_PATTERN)


class AgentChatResponse(BaseModel):
    thread_id: str
    answer: str | None
    # "本轮产物能不能直接用"（展示语义）：errors 空且 answer 非空 → ok。
    # 与 history 的 history_status（记忆语义：本轮有没有失败记录）刻意不同名、
    # 不同判据——同名会让两个判据长得一样（Q6 裁定 B）。
    answer_status: Literal["ok", "failed"]
    errors: list[str]
