"""LLM 初始化唯一入口（AGENTS.md §4 规则 8）。

业务代码不得自行实例化模型客户端，一律通过 get_llm() 获取。
本模块不发起网络请求：构造 OpenAI-compatible 客户端是纯本地动作。
"""

from functools import lru_cache
from typing import Any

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
