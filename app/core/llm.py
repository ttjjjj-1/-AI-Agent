"""LLM 初始化唯一入口（AGENTS.md §4 规则 8）。

业务代码不得自行实例化模型客户端，一律通过 get_llm() 获取。
本模块不发起网络请求：构造 OpenAI-compatible 客户端是纯本地动作。
"""

import asyncio
from dataclasses import dataclass
from functools import lru_cache
from itertools import groupby
from time import perf_counter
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
    # base_url 不能为空：openai 在 base_url 为 None 时会回落到 https://api.openai.com/v1
    # （先看 OPENAI_BASE_URL 环境变量），也就是把智谱的 key 静默发给 OpenAI —— 一个
    # 既泄露凭据目标又难以归因的错法。空串同样是"没配"，这里一并拒掉。
    if not settings.zhipuai_api_base.strip():
        raise LLMConfigError("LLM 未配置：ZHIPUAI_API_BASE 为空")
    try:
        # Timeout 必须来自 httpx2：openai 3.29 的 _base_client 用的就是 httpx2，
        # 传 httpx 0.28 的 Timeout 实例它认不出来。两个包在本环境里同时存在，
        # 所以这里不能"随便 import 一个 httpx"。
        from httpx2 import Timeout
        from openai import OpenAI
    except ImportError as exc:
        raise LLMConfigError("LLM SDK 未安装：openai / httpx2") from exc
    return OpenAI(
        api_key=api_key.get_secret_value(),
        base_url=settings.zhipuai_api_base,
        # write/pool 跟随 read：当前只关心"响应别挂太久"，不单独调它们。
        # 上界由配置决定，SDK 默认是 read=600s、retries=2（最坏 30 分钟）。
        timeout=Timeout(
            connect=settings.llm_connect_timeout_s,
            read=settings.llm_read_timeout_s,
            write=settings.llm_read_timeout_s,
            pool=settings.llm_read_timeout_s,
        ),
        max_retries=settings.llm_max_retries,
    )


@dataclass(frozen=True)
class ChatResult:
    """一次对话补全的归一化结果：内容 + 可观测性元数据。

    token 与 finish_reason 都可能缺失（桩客户端、兼容端点不给 usage），所以默认 None；
    节点只读这些属性，不碰 SDK 的响应形状。
    """

    content: str
    latency_ms: float = 0.0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None
    model: str | None = None


def _usage_counts(response: Any) -> tuple[int | None, int | None]:
    """尽量取出 usage；缺失时两个计数都是 None，不猜 0。"""
    usage = getattr(response, "usage", None)
    if usage is None:
        return None, None
    return getattr(usage, "prompt_tokens", None), getattr(usage, "completion_tokens", None)


async def chat_meta(client: Any, *, system: str, user: str, model: str) -> ChatResult:
    """单次对话补全，返回内容与可观测性元数据。

    SDK 响应形状只在这个文件里出现：调用方拿到的是 ChatResult，不是 SDK 对象。
    `usage` / `finish_reason` 在兼容端点或测试桩里可能不存在，按 None 处理。

    之所以是 async 却又用 to_thread：get_llm() 返回的是同步 OpenAI 客户端，
    在 async 节点里直接同步调用会阻塞事件循环。把阻塞点收在这一处，节点只管 await；
    换成 AsyncOpenAI 要改 get_llm() 的返回契约，那是单独一次决定。

    content 非字符串（推理模型可能只给 reasoning）时返回空串，由调用方判失败——
    这里不做重试，也不替业务层决定怎么解释模型输出。
    """
    started = perf_counter()
    response = await asyncio.to_thread(
        client.chat.completions.create,
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
    )
    elapsed_ms = (perf_counter() - started) * 1000
    choice = response.choices[0]
    content = choice.message.content
    prompt_tokens, completion_tokens = _usage_counts(response)
    return ChatResult(
        content=content if isinstance(content, str) else "",
        latency_ms=elapsed_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        finish_reason=getattr(choice, "finish_reason", None),
        model=model,
    )


async def chat(client: Any, *, system: str, user: str, model: str) -> str:
    """单次对话补全的字符串视图：保留原签名/行为，内部走 chat_meta。"""
    result = await chat_meta(client, system=system, user=user, model=model)
    return result.content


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
    # 这一次模型调用的墙钟耗时。带默认值，所以只关心工具形状的老调用点不用改。
    latency_ms: float = 0.0
    # 可观测性元数据：与 ChatResult 同口径，缺失时为 None（桩客户端通常不提供 usage）。
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    finish_reason: str | None = None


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


TOOL_RESULT_LIMIT = 2000
_TRUNCATION_SUFFIX = "\n...[结果被截断，原长度 {original} 字符]"


def _compress_tool_result(result: str) -> str:
    """回放出口的压缩（Day 20 R1，方案 A 阈值截断）。

    只作用于回喂给模型的消息，State 里的原始结果不动——analysis 读的是全量
    observations，这是"两条视图"里的另一条。按字符数计，不用字节数。
    """
    if len(result) <= TOOL_RESULT_LIMIT:
        return result
    return result[:TOOL_RESULT_LIMIT] + _TRUNCATION_SUFFIX.format(original=len(result))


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
            {
                "role": "tool",
                "tool_call_id": call.call_id,
                "content": _compress_tool_result(call.result),
            }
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
    started = perf_counter()
    response = await asyncio.to_thread(
        client.chat.completions.create,
        model=model,
        messages=_to_tool_messages(system, user, turns),
        tools=list(tools),
        tool_choice="auto",
    )
    elapsed_ms = (perf_counter() - started) * 1000
    choice = response.choices[0]
    message = choice.message
    raw_calls = getattr(message, "tool_calls", None) or []
    prompt_tokens, completion_tokens = _usage_counts(response)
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
        latency_ms=elapsed_ms,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        finish_reason=getattr(choice, "finish_reason", None),
    )
