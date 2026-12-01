# 数字锁定表

面试时如果被问"你这个数字是怎么来的"，能当场跑一遍验证命令。
**只填亲自验证过的数字**；每条都给出可执行命令（在仓库根目录、conda 环境 `agentops` 下）。

| # | 数字 | 值 | 验证命令 | 最后验证 |
|---|---|---|---|---|
| 1 | 全量测试 | **562 passed** | `PYTHONPATH=. python -m pytest -q` | 2026-10-28 |
| 2 | 工具数 | **8** | `grep -c "^    ToolSpec(" app/tools/registry.py` | 2026-10-28 |
| 3 | OpenAPI 路由数 | **11** | `PYTHONPATH=. python -c "from tests.test_agent_graph import EXPECTED_ROUTE_PATHS as P; print(len(P))"` | 2026-10-28 |
| 4 | T3 端到端 | **verdict=1，答案含 49.68** | `PYTHONPATH=. python -c "import csv;r=list(csv.DictReader(open('evals/results/day22-cross-turn-20261027-T3.csv',encoding='utf-8')))[0];print(r['cross_turn_verdict'], '49.68' in r['answer_excerpt'])"` → `1 True` | 2026-10-28 |
| 5 | T1 端到端 | **verdict=1（无回归）** | `PYTHONPATH=. python -c "import csv;r=list(csv.DictReader(open('evals/results/day22-cross-turn-20261027-T1.csv',encoding='utf-8')))[0];print(r['cross_turn_verdict'])"` → `1` | 2026-10-28 |
| 6 | Query Rewrite 离线对比 | **raw 未命中 → rewritten 命中压缩机手册 §2（第 5 位）** | `cat evals/results/day22-rewrite-offline-20261027.txt` | 2026-10-28 |
| 7 | MCP 暴露工具数 | **2**（`get_device_health_summary` / `query_work_order`） | `PYTHONPATH=. python -m pytest tests/test_mcp_server.py -k tools_list -q` → 1 passed | 2026-10-28 |
| 8 | MCP 测试数 | **11 passed** | `PYTHONPATH=. python -m pytest tests/test_mcp_server.py -q` | 2026-10-28 |
| 9 | Docker 镜像大小 | **455MB**（压缩 98MB） | `docker images ai-agent-app --format "{{.Size}}"` | 2026-10-28 |
| 10 | 镜像内无 `.env` | **no-env-in-image** | `docker run --rm --entrypoint sh ai-agent-app:latest -c 'test -e /app/.env && echo LEAK \|\| echo no-env-in-image'` | 2026-10-28 |
| 11 | 容器内 chat | **1 次请求，HTTP 200** | `grep -c "HTTP_STATUS=200" evals/results/day24-docker-20261028.log` → `1` | 2026-10-28 |
| 12 | Day 19 SSE 事件顺序 | **intent → tool → answer → done** | `PYTHONPATH=. python -c "import json;print(json.load(open('evals/results/day19-sse-stream-20261027.json',encoding='utf-8'))['event_types'])"` | 2026-10-27 |
| 13 | M-9 两进程重启 | **total_llm_calls=8** | `PYTHONPATH=. python -c "import json;print(json.load(open('evals/results/m9-restart-20261025.json',encoding='utf-8'))['checks']['total_llm_calls'])"` | 2026-10-25 |
| 14 | 面试话术段数 | **10** | `grep -c "^## [0-9]" docs/interview-notes.md` | 2026-10-28 |
| 15 | 已知缺口登记行数 | **50**（主表 29 + 工程风险 21） | `awk '/^### 已知缺口汇总/,/^### 冒烟后清理/' docs/development-log.md \| grep -cE '^\| (G-\|O-\|S-\|R1\|QR-\|MCP-\|DK-)'` | 2026-10-28 |

## 口径说明

- **历史值不锁定**：开发日志（`docs/development-log.md`）各 Day 小节里的 `N passed` 是当日当时值（如 Day 19 的 535、Day 20 的 539），保留作演进记录；当前基线只认本表第 1 行。
- **三处一致**：`docs/development-log.md`、`docs/interview-notes.md` 与本表出现冲突时，以本表为准（先改本表需重跑验证命令）。
- **不锁未验证数字**：MCP-2..9、DK-*、QR-2..7 等风险清单里的“预估”不进入本表。
