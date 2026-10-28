"""最小 MCP 客户端演示（Day 23）：subprocess 拉起 stdio server，走完整链路。

链路：initialize → notifications/initialized → tools/list → tools/call（两个只读工具）
→ 一次未知工具（演示 JSON-RPC 错误形状）。请求/响应原文全部打印并落盘。
"""

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOG_PATH = ROOT / "evals" / "results" / "day23-mcp-20261027.log"


class StdioClient:
    def __init__(self) -> None:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT)
        env["PYTHONIOENCODING"] = "utf-8"
        self.process = subprocess.Popen(
            [sys.executable, "-u", "mcp_server/server.py"],
            cwd=str(ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self._responses: queue.Queue[str] = queue.Queue()
        self.transcript: list[str] = []
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        threading.Thread(target=self._pump_stderr, daemon=True).start()

    def _pump_stdout(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._responses.put(line)

    def _pump_stderr(self) -> None:
        assert self.process.stderr is not None
        for line in self.process.stderr:
            self._record(f"[server stderr] {line.rstrip()}")

    def _record(self, text: str) -> None:
        print(text)
        self.transcript.append(text)

    def send(self, payload: dict) -> None:
        line = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        self._record(f"[client→server] {line}")
        assert self.process.stdin is not None
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()

    def recv(self, timeout: float = 15.0) -> dict:
        try:
            line = self._responses.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("等待 MCP 响应超时") from None
        self._record(f"[server→client] {line.rstrip()}")
        return json.loads(line)

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.kill()


def main() -> int:
    client = StdioClient()
    try:
        client.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "smartops-demo", "version": "0.1"},
                },
            }
        )
        init_result = client.recv()["result"]
        client._record(
            f"[client] 握手完成：protocol={init_result['protocolVersion']} "
            f"server={init_result['serverInfo']['name']}"
        )

        client.send({"jsonrpc": "2.0", "method": "notifications/initialized"})

        client.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = client.recv()["result"]["tools"]
        client._record(f"[client] tools/list 返回 {len(tools)} 个工具：{[t['name'] for t in tools]}")

        client.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "get_device_health_summary",
                    "arguments": {"device_id": 3},
                },
            }
        )
        health = client.recv()["result"]
        summary = json.loads(health["content"][0]["text"])
        client._record(
            f"[client] 健康摘要：device_id={summary['device_id']} "
            f"status={summary.get('status')} 温度={summary.get('latest_temperature')}"
        )

        client.send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "query_work_order",
                    "arguments": {"device_id": 3, "limit": 3},
                },
            }
        )
        orders = client.recv()["result"]
        order_payload = json.loads(orders["content"][0]["text"])
        client._record(f"[client] 工单查询：returned={order_payload['returned']}")

        client.send(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "delete_all_devices", "arguments": {}},
            }
        )
        unknown = client.recv()
        client._record(
            f"[client] 未知工具按预期被拒：code={unknown['error']['code']} "
            f"message={unknown['error']['message']}"
        )
    finally:
        client.close()

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    LOG_PATH.write_text("\n".join(client.transcript) + "\n", encoding="utf-8")
    print(f"\n证据已写入 {LOG_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
