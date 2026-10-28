"""MCP stdio Server 主入口（Day 23，方案 B：手动 JSON-RPC，零新依赖）。

协议要点（MCP 2025-06-18）：
- stdio 传输是**按行分隔的 JSON-RPC 2.0**：每行一条 UTF-8 消息，行内禁止换行；
- **stdout 是纯协议流**——任何诊断都必须走 stderr，否则真实客户端解析失败；
- 握手顺序：`initialize`（请求/响应）→ `notifications/initialized`（通知，无响应）
  → `tools/list` / `tools/call`。

错误分两层：
- JSON-RPC error（协议层）：未知方法 -32601、未知工具 -32602、解析失败 -32700；
- 工具执行层：参数校验失败 / 业务异常 → `result.isError = true` + 文本，
  不回 JSON-RPC error——「工具跑失败了」和「你不会用协议」是两种问题。

本模块只做适配：工具清单与参数 schema 全部来自 `app.tools.registry`，不在这里
另写一份；暴露范围由 `EXPOSED_TOOLS` 白名单钉死（只读、只依赖 session_factory）。
"""

import asyncio
import json
import sys
from typing import Any, AsyncIterable, Callable

PROTOCOL_VERSION = "2025-06-18"
SERVER_INFO = {"name": "smartops-mcp", "version": "0.1.0"}

# 只暴露两个只读工具：它们都只依赖 session_factory，MCP 进程无需建索引/调模型。
EXPOSED_TOOLS = ("get_device_health_summary", "query_work_order")


class JsonRpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _log(message: str) -> None:
    # 唯一的诊断出口：stdout 只许协议流。
    print(message, file=sys.stderr, flush=True)


def _dump(payload: dict[str, Any]) -> str:
    # 紧凑分隔符 + ensure_ascii=False：中文可读，且消息内绝无真实换行。
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n"


def _tool_entries() -> list[dict[str, Any]]:
    from app.tools.registry import resolve

    entries: list[dict[str, Any]] = []
    for name in EXPOSED_TOOLS:
        spec = resolve(name)
        if spec is None:
            raise RuntimeError(f"注册表缺少工具 {name}")
        entries.append(
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.params_model.model_json_schema(),
            }
        )
    return entries


def _validation_detail(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if not callable(errors):
        return type(exc).__name__
    details = []
    for error in errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        details.append(f"{location}: {error.get('msg')}")
    return "；".join(details) if details else type(exc).__name__


def _tool_error(text: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": True}


async def _invoke_tool(arguments: dict[str, Any], session_factory: Any) -> dict[str, Any]:
    import pydantic

    from app.tools.registry import resolve

    name = arguments.get("name")
    if name not in EXPOSED_TOOLS:
        raise JsonRpcError(-32602, f"Unknown tool: {name}")

    spec = resolve(str(name))
    if spec is None:  # 白名单与注册表不一致属于部署错误
        raise JsonRpcError(-32602, f"Unknown tool: {name}")
    unsupported = [dep for dep in spec.deps if dep != "session_factory"]
    if unsupported:
        raise RuntimeError(f"工具 {name} 依赖 {unsupported}，MCP 适配器不提供")

    try:
        validated = spec.params_model.model_validate(arguments.get("arguments") or {})
    except pydantic.ValidationError as exc:
        return _tool_error(f"参数不合法：{_validation_detail(exc)}")
    except Exception as exc:
        return _tool_error(f"参数不合法：{type(exc).__name__}")

    try:
        payload = await spec.fn(**validated.model_dump(), session_factory=session_factory)
    except Exception as exc:
        # 与 Agent 侧同一条脱敏边界：只回类型名，不回 str(exc)。
        return _tool_error(f"执行失败：{type(exc).__name__}")

    text = json.dumps(payload, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}]}


async def process_message(
    message: dict[str, Any], *, session_factory: Any
) -> dict[str, Any] | None:
    """处理一条 JSON-RPC 消息；通知返回 None（不写 stdout）。"""
    if message.get("jsonrpc") != "2.0":
        raise JsonRpcError(-32600, "Invalid Request: jsonrpc must be '2.0'")
    request_id = message.get("id")
    is_notification = "id" not in message
    method = message.get("method")
    if not isinstance(method, str):
        raise JsonRpcError(-32600, "Invalid Request: method must be a string")

    if method == "initialize":
        result: dict[str, Any] = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": dict(SERVER_INFO),
        }
    elif method == "notifications/initialized":
        return None
    elif method == "tools/list":
        result = {"tools": _tool_entries()}
    elif method == "tools/call":
        result = await _invoke_tool(message.get("params") or {}, session_factory)
    else:
        raise JsonRpcError(-32601, f"Method not found: {method}")

    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


async def serve(
    lines: AsyncIterable[str],
    write: Callable[[str], None],
    *,
    session_factory: Any = None,
) -> None:
    """逐行读、逐行写；解析错误也按 JSON-RPC 回一条，不往下崩。"""
    async for raw in lines:
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            write(_dump({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}))
            continue
        if not isinstance(message, dict):
            write(_dump({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}))
            continue

        try:
            response = await process_message(message, session_factory=session_factory)
        except JsonRpcError as exc:
            if "id" not in message:
                continue
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "error": {"code": exc.code, "message": exc.message},
            }
        if response is not None:
            write(_dump(response))


async def _stdin_lines() -> AsyncIterable[str]:
    while True:
        line = await asyncio.to_thread(sys.stdin.readline)
        if not line:
            return
        yield line


def main() -> int:
    from app.core.database import async_session

    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    _log(f"smartops-mcp: stdio server started (protocol {PROTOCOL_VERSION})")

    def write(text: str) -> None:
        sys.stdout.write(text)
        sys.stdout.flush()

    asyncio.run(serve(_stdin_lines(), write, session_factory=async_session))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
