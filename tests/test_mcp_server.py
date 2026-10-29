"""Day 23：MCP stdio 适配器的分发测试——内存 IO，零子进程、零真机。

协议不变量比工具结果更重要，所以断言顺序是：先锁 initialize/tools/list 的形状，
再锁错误两分层（JSON-RPC error vs result.isError），最后单独锁"stdout 只有 JSON 行"。
"""

import ast
import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_server import server as mcp_server
from tests import _seed
from tests.conftest import _truncate

SERVER_SOURCE = Path(mcp_server.__file__).read_text(encoding="utf-8")


@pytest.fixture
async def tool_db(
    test_schema: None, test_sessionmaker: async_sessionmaker[AsyncSession]
) -> async_sessionmaker[AsyncSession]:
    await _truncate(test_sessionmaker)
    yield test_sessionmaker
    await _truncate(test_sessionmaker)


async def _seeded_device(session_factory: Any) -> int:
    async with session_factory() as session:
        device = await _seed.add_device(session, "MCP-001")
    return device.id


async def _run(lines: list[str], session_factory: Any = None) -> list[str]:
    written: list[str] = []

    async def _lines():
        for line in lines:
            yield line

    await mcp_server.serve(_lines(), written.append, session_factory=session_factory)
    return written


def _request(message_id: Any, method: str, params: dict | None = None) -> str:
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": message_id, "method": method}
    if params is not None:
        message["params"] = params
    return json.dumps(message, ensure_ascii=False)


async def test_initialize_returns_protocol_version_capabilities_and_server_info():
    written = await _run(
        [
            _request(
                1,
                "initialize",
                {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0.1"},
                },
            )
        ]
    )

    response = json.loads(written[0])
    assert response["jsonrpc"] == "2.0"
    assert response["id"] == 1
    result = response["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"] == {"tools": {"listChanged": False}}
    assert result["serverInfo"]["name"] == "smartops-mcp"


async def test_tools_list_returns_exactly_the_two_readonly_tools():
    written = await _run([_request(2, "tools/list")])

    tools = json.loads(written[0])["result"]["tools"]
    assert [tool["name"] for tool in tools] == [
        "get_device_health_summary",
        "query_work_order",
    ]
    for tool in tools:
        schema = tool["inputSchema"]
        assert schema["type"] == "object"
        assert "device_id" in schema["properties"]
        assert schema["required"] == ["device_id"]
        assert tool["description"]


async def test_tools_call_health_returns_json_content(tool_db):
    device_id = await _seeded_device(tool_db)
    written = await _run(
        [
            _request(
                3,
                "tools/call",
                {"name": "get_device_health_summary", "arguments": {"device_id": device_id}},
            )
        ],
        session_factory=tool_db,
    )

    result = json.loads(written[0])["result"]
    assert "isError" not in result or result.get("isError") is False
    payload = json.loads(result["content"][0]["text"])
    assert payload["device_id"] == device_id


async def test_tools_call_unknown_tool_is_a_jsonrpc_error_minus_32602():
    written = await _run(
        [_request(4, "tools/call", {"name": "delete_all_devices", "arguments": {}})]
    )

    response = json.loads(written[0])
    assert "result" not in response
    assert response["error"]["code"] == -32602
    assert "delete_all_devices" in response["error"]["message"]


async def test_tools_call_invalid_arguments_returns_iserror_not_jsonrpc_error(tool_db):
    written = await _run(
        [
            _request(
                5,
                "tools/call",
                {"name": "get_device_health_summary", "arguments": {"device_id": 0}},
            )
        ],
        session_factory=tool_db,
    )

    response = json.loads(written[0])
    assert "error" not in response
    result = response["result"]
    assert result["isError"] is True
    assert "参数不合法" in result["content"][0]["text"]


async def test_unknown_method_is_minus_32601_and_notifications_get_no_reply():
    written = await _run(
        [
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            _request(6, "prompts/list"),
        ]
    )

    assert len(written) == 1, "通知不得有响应"
    response = json.loads(written[0])
    assert response["error"]["code"] == -32601


@pytest.mark.parametrize("message_id", [7, "call-7"])
async def test_id_is_echoed_with_original_type(message_id: Any):
    written = await _run([_request(message_id, "tools/list")])

    response = json.loads(written[0])
    assert response["id"] == message_id
    assert type(response["id"]) is type(message_id)


async def test_stdout_carries_only_json_lines(tool_db):
    """最关键的一条：stdout 是纯协议流。

    诊断/启动信息只能去 stderr；任何一行非 JSON 都会让真实 MCP 客户端解析失败。
    """
    device_id = await _seeded_device(tool_db)
    written = await _run(
        [
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            _request(8, "initialize", {"protocolVersion": "2025-06-18"}),
            _request(9, "tools/list"),
            _request(
                10,
                "tools/call",
                {"name": "get_device_health_summary", "arguments": {"device_id": device_id}},
            ),
            _request(11, "prompts/list"),
            "",
            "not-json",
        ],
        session_factory=tool_db,
    )

    assert written, "至少要有响应"
    for line in written:
        assert line.endswith("\n"), "每条响应必须换行分隔"
        assert "\n" not in line[:-1], "单条消息内部不得含换行"
        payload = json.loads(line)  # 解析失败即说明 stdout 被污染
        assert payload["jsonrpc"] == "2.0"


def test_server_source_prints_only_to_stderr():
    """结构守卫：服务端任何 `print(...)` 都必须显式 file=sys.stderr。"""
    tree = ast.parse(SERVER_SOURCE)
    offenders: list[int] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "print"
        ):
            files = [kw for kw in node.keywords if kw.arg == "file"]
            if not files or not isinstance(files[0].value, ast.Attribute):
                offenders.append(node.lineno)
    assert offenders == [], f"stdout 打印会破坏协议流：行 {offenders}"


def test_exposed_tools_all_exist_in_registry():
    """白名单与注册表不许漂移：写错名字会在启动前就暴露，而不是等客户端 tools/call。"""
    from app.tools.registry import resolve

    missing = [name for name in mcp_server.EXPOSED_TOOLS if resolve(name) is None]
    assert missing == []
    assert len(mcp_server.EXPOSED_TOOLS) == 2
