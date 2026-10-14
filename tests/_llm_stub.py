"""测试用 LLM 桩：脚本化响应，零网络。

放在 tests/ 下共用，因为 Day 5 与 Day 6 两个测试文件都需要"既能返回文本、又能
返回 tool_calls"的同一个形状；各写一份必然出现"一边能演工具、另一边不能"的漂移。
"""

from dataclasses import dataclass, field
from typing import Any

from openai.types.chat import ChatCompletionMessageToolCall
from openai.types.chat.chat_completion_message import ChatCompletionMessage
from openai.types.chat.chat_completion_message_tool_call import Function


@dataclass
class ToolReply:
    """一次"模型要求调用工具"的响应。args 给 dict，由桩序列化成 JSON 字符串。"""

    calls: list[tuple[str, Any]]
    content: str = ""


def tool_calls(*calls: tuple[str, Any], content: str = "") -> ToolReply:
    return ToolReply(calls=list(calls), content=content)


def text(content: str) -> str:
    return content


@dataclass
class StubLLM:
    """实现 `.chat.completions.create`，按调用顺序吐出 responses 里的脚本。

    记录 requests（含 messages / tools / tool_choice），测试据此断言"模型到底看见了
    什么"——参数纠正是否成立，全看上一轮的结果有没有真的回喂给它。
    """

    responses: list[str | ToolReply]
    requests: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.chat = _Chat(self)

    def next_request(self) -> dict[str, Any]:
        return self.requests[-1]

    def roles(self, index: int) -> list[str]:
        return [message["role"] for message in self.requests[index]["messages"]]

    def system_prompt(self, index: int) -> str:
        return self.requests[index]["messages"][0]["content"]


@dataclass
class _Chat:
    stub: "StubLLM"

    def __post_init__(self) -> None:
        self.completions = _Completions(self.stub)


class _Completions:
    def __init__(self, stub: StubLLM) -> None:
        self._stub = stub

    def create(self, **kwargs: Any) -> Any:
        self._stub.requests.append(kwargs)
        reply = self._stub.responses[len(self._stub.requests) - 1]
        if isinstance(reply, ToolReply):
            tool_calls_payload = [
                ChatCompletionMessageToolCall(
                    id=f"call_{len(self._stub.requests)}_{i}",
                    type="function",
                    function=Function(
                        name=name,
                        arguments=args if isinstance(args, str) else _dumps(args),
                    ),
                )
                for i, (name, args) in enumerate(reply.calls)
            ]
            return _response(
                ChatCompletionMessage(
                    role="assistant", content=reply.content, tool_calls=tool_calls_payload
                )
            )
        return _response(
            ChatCompletionMessage(role="assistant", content=reply, tool_calls=None)
        )


def _dumps(args: Any) -> str:
    import json

    return json.dumps(args, ensure_ascii=False)


def _response(message: ChatCompletionMessage) -> Any:
    from openai.types.chat import ChatCompletion

    return ChatCompletion(
        id="chatcmpl-stub",
        choices=[
            {
                "finish_reason": "tool_calls" if message.tool_calls else "stop",
                "index": 0,
                "message": message,
            }
        ],
        created=0,
        model="stub",
        object="chat.completion",
    )
