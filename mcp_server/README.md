# SmartOps MCP Server（最小可讲版本）

把两个只读 Tool 通过 MCP 协议暴露给外部 AI 客户端。**手动实现最小 JSON-RPC，
零新依赖**（官方 `mcp` SDK 未安装，装它要带进 `httpx-sse` / `sse-starlette` /
`python-multipart` 三个新依赖——本轮按裁定不引入）。

## 协议

- **规范版本**：固定 `2025-06-18`（握手时回给客户端的 `protocolVersion`）
- **传输**：stdio；**按行分隔的 JSON-RPC 2.0**，每行一条 UTF-8 消息，行内禁止换行
- **stdout 是纯协议流**：任何诊断只写 stderr（有 AST 测试钉住服务端所有 `print` 必须 `file=sys.stderr`）

## 支持的方法

| 方法 | 类型 | 说明 |
|---|---|---|
| `initialize` | 请求 | 回 `protocolVersion` / `capabilities.tools.listChanged=false` / `serverInfo` |
| `notifications/initialized` | 通知 | 无响应 |
| `tools/list` | 请求 | 从 `app.tools.registry` 生成，白名单恰好两个工具 |
| `tools/call` | 请求 | `{name, arguments}` → `{content:[{type:"text",text}], isError?}` |

暴露范围（`mcp_server/server.py` 的 `EXPOSED_TOOLS`）：

1. `get_device_health_summary`
2. `query_work_order`

两者都只依赖 `session_factory`（MCP 进程用 `app.core.database.async_session` 注入）。
`search_knowledge` 需要 retriever/rewriter——不在 MCP 暴露，避免外部客户端触发建索引与模型调用。

## 错误形状（两层）

| 层 | 场景 | 形状 |
|---|---|---|
| JSON-RPC error | 解析失败 / 非法请求 / 未知方法 / 未知工具 | `error.code` = `-32700` / `-32600` / `-32601` / `-32602` |
| 工具执行层 | 参数校验失败 / 业务异常 | `result.isError = true` + `content[0].text`（参数不合法带字段级原因；执行失败只回异常类型名，不回 `str(exc)`） |

「工具跑失败了」和「你不会用协议」是两种问题，所以分层——客户端可以对前者提示用户改参数，
对后者按协议错误处理。

## 边界（明确不做）

- **不做鉴权/审计**：MCP 层是适配器，不是第二道边界；暴露到生产前需要单独的鉴权与审计设计
- **不改注册表**：工具清单/schema/风险等级仍以 `app.tools.registry` 为唯一授权来源
- **不碰 Agent/State**：不 import `app.agent`，不改 State schema
- **不支持 Streamable HTTP / SSE 传输**：只做 stdio 本地演示

## 运行与验证

```bash
# 全量测试（含 MCP 10 条）
PYTHONPATH=. python -m pytest tests/test_mcp_server.py -q

# 端到端演示：subprocess 拉起 server，跑 initialize → tools/list → tools/call
PYTHONPATH=. python scripts/mcp_client_demo.py
# 证据落 evals/results/day23-mcp-*.log
```

演示需要开发库（`smartops`）可连；设备 3 存在即可（`scripts/init_data.py` 播种）。
