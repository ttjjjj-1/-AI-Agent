"""LLM 初始化唯一入口（AGENTS.md §4 规则 8）。

业务代码不得自行实例化模型客户端，一律通过 get_llm() 获取。
本模块不发起网络请求：构造 OpenAI-compatible 客户端是纯本地动作。
"""

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from typing import Any, Sequence

from app.core.config import get_settings


class LLMConfigError(RuntimeError):
    """LLM 配置不可用。

    消息只说明缺了哪一项配置，不含密钥、base_url 或任何连接信息。
    """


@lru_cache
def get_llm() -> Any:
    """返回 OpenAI-compatible 客户端（当前对接智谱 GLM 的兼容端点）。

    返回类型标注为 Any：openai 在函数内部延迟导入，未安装该依赖时本模块仍可被
    import，配置读取与异常类型不受影响。
    """
    settings = get_settings()
    api_key = settings.zhipuai_api_key
    # 空串也要当作未配置：.env 里留着 ZHIPUAI_API_KEY= 时，构造出一个必然 401 的
    # 客户端比直接报错更难排查。
    if api_key is None or not api_key.get_secret_value():
        raise LLMConfigError("LLM 未配置：缺少 ZHIPUAI_API_KEY")
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise LLMConfigError("LLM SDK 未安装：openai") from exc
    return OpenAI(
        api_key=api_key.get_secret_value(),
        base_url=settings.zhipuai_api_base,
    )


async def chat(client: Any, *, system: str, user: str, model: str) -> str:
    """单次对话补全：只封装 SDK 调用，不含任何业务判断。

    之所以是 async 却又用 to_thread：get_llm() 返回的是同步 OpenAI 客户端，
    在 async 节点里直接同步调用会阻塞事件循环。把阻塞点收在这一处，节点只管 await；
    换成 AsyncOpenAI 要改 get_llm() 的返回契约，那是单独一次决定。

    content 非字符串（推理模型可能只给 reasoning）时返回空串，由调用方判失败——
    这里不做重试，也不替业务层决定怎么解释模型输出。
    """
    response = await asyncio.to_thread(
        client.chat.completions.create,
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    content = response.choices[0].message.content
    return content if isinstance(content, str) else ""


@dataclass(frozen=True)
class ToolCall:
    """模型请求的一次工具调用。arguments 保持**原始字符串**：解析与校验是调用方的事。"""

    call_id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class ToolCallResult:
    content: str
    tool_calls: tuple[ToolCall, ...]


@dataclass(frozen=True)
class ToolTurn:
    """一次已经发生的工具往返，由调用方填语义内容。

    有了它，模型才能看见"我上一轮要了什么、拿到什么/错在哪"，参数纠正才有意义。
    节点只传这些数据，不碰 SDK 的消息字典形状。

    round_no 是**分组键**：协议要求同一轮里模型发起的 N 个调用，必须是
    "1 条 assistant 消息（含 N 个 tool_calls） + N 条 tool 消息"。没有轮次信息就
    无法判断哪些调用同源，只能错拆成 N 组。
    """

    round_no: int
    call_id: str
    name: str
    arguments: str
    result: str


def _to_tool_messages(
    system: str, user: str, turns: Sequence[ToolTurn]
) -> list[dict[str, Any]]:
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]
    # 按 round_no 相邻分组：tool_inputs 是按轮次整批追加的，同轮必然相邻，
    # 所以这里用 groupby 而不是先排序——排序会悄悄掩盖"记录顺序不等于调用顺序"的问题。
    for _, group in groupby(turns, key=lambda turn: turn.round_no):
        calls = list(group)
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": call.call_id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in calls
                ],
            }
        )
        messages.extend(
            {"role": "tool", "tool_call_id": call.call_id, "content": call.result}
            for call in calls
        )
    return messages


async def chat_with_tools(
    client: Any,
    *,
    system: str,
    user: str,
    tools: Sequence[dict[str, Any]],
    model: str,
    turns: Sequence[ToolTurn] = (),
) -> ToolCallResult:
    """带工具的一次补全。SDK 的字段形状只在这个函数里出现。

    只负责发请求、把响应归一成 ToolCallResult；不解析 arguments、不判断授权、
    不执行任何东西——那些属于 Agent 层。
    """
    response = await asyncio.to_thread(
        client.chat.completions.create,
        model=model,
        messages=_to_tool_messages(system, user, turns),
        tools=list(tools),
        tool_choice="auto",
    )
    message = response.choices[0].message
    raw_calls = getattr(message, "tool_calls", None) or []
    return ToolCallResult(
        content=message.content if isinstance(message.content, str) else "",
        tool_calls=tuple(
            ToolCall(
                call_id=call.id,
                name=call.function.name,
                arguments=call.function.arguments,
            )
            for call in raw_calls
        ),
    )
