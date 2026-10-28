"""MCP（Model Context Protocol）stdio 适配器：把只读 Tool 暴露给外部 AI 客户端。

方案 B（Day 23 裁定）：手动实现最小 JSON-RPC，零新依赖。协议版本固定 2025-06-18。
本包是**适配器**，不是第二套业务实现——注册表仍是唯一授权来源。
"""
