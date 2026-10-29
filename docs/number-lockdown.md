# 数字锁定表

面试时如果被问"你这个数字是怎么来的"，能当场跑一遍验证命令。
**只填亲自验证过的数字**；没验证的留占位，Day 21 收尾时统一补齐。

| 数字 | 值 | 验证命令 | 最后验证 |
|---|---|---|---|
| 全量测试 | 562 passed | `PYTHONPATH=. python -m pytest -q` | Day 24（2026-10-28） |
| Query Rewrite 离线对比 | 「比正常范围高多少」raw 未命中 → rewritten 命中压缩机手册 §2（第 5 位） | `cat evals/results/day22-rewrite-offline-20261027.txt` | Day 22（2026-10-27） |
| MCP 暴露工具数 | 2（`get_device_health_summary` / `query_work_order`） | `PYTHONPATH=. python -m pytest tests/test_mcp_server.py -k tools_list -q` | Day 23（2026-10-28） |
| MCP 测试数 | 11 passed | `PYTHONPATH=. python -m pytest tests/test_mcp_server.py -q` | Day 24（2026-10-28） |
| Docker 镜像大小 | 455MB（压缩 98MB） | `docker images ai-agent-app --format "{{.Size}}"` | Day 24（2026-10-28） |
| 容器 /health 就绪 | up 后 3 秒 200 | `docker compose up -d` 后轮询 `curl /health` | Day 24（2026-10-28） |
| 容器内 chat | 1 次真机，200，answer 含 109.68 | `evals/results/day24-docker-20261028.log` | Day 24（2026-10-28） |

## 待补全（Day 21，占位）

| 数字 | 值 | 验证命令 | 状态 |
|---|---|---|---|
| 工具数 | 占位 | registry 内 `ToolSpec(` 计数 | 未验证 |
| OpenAPI 路由数 | 占位 | `pytest tests/test_agent_graph.py -k route_table` | 未验证 |
| T3 端到端 | 占位 | `evals/results/day22-cross-turn-20261027-T3.csv` | 统一锁定留 Day 21 |
| 已知缺口数 | 占位 | 对 README 已知缺口汇总表逐行计数 | 未验证 |
| Day 19 SSE 真机调用数 | 占位 | `evals/results/day19-sse-stream-20261027.log` | 未验证 |
| Day 20 R1 真机调用数 | 占位 | `evals/results/day20-*` | 未验证 |
| M-9 两进程重启调用数 | 占位 | Day 16 验证记录 | 未验证 |
