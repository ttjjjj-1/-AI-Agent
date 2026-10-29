# 面试话术草稿（Day 16）

> 每段按“问题 → 发现 → 修法 → 证据”组织，目标 30 秒内讲完。不要把重点放在“我做了什么”，放在“我发现了什么、为什么这样改”。

## 1. Agent 循环的三层上限

- **问题**：工具调用回环如果没有上界，模型可以一直“再调一次”，而 LangGraph 1.2.15 的默认 `recursion_limit` 实测是 **10007**，在这个量级上等于没有保护。
- **发现**：只靠框架兜底不够，必须在业务层有硬上限；而且“轮数上限”和“连续失败即停”是两件事，前者防慢，后者防错。
- **修法**：`MAX_TOOL_ROUNDS=4` 硬截；连续两轮没有任何成功执行就立即停；最后用 `recursion_limit=18` 作为框架层保险。判据只保留一份，路由和错误记录共用。
- **证据**：上限/停滞回归测试 + 全量 513 passed；真机冒烟也验证了到上限会如实停住，不会无限烧调用。

## 2. RAG 的块级 92.9% vs 节级 60.7%

- **问题**：检索质量到底该看哪个数？块级命中 92.9%（k=5），节级只有 60.7%，看起来像“质量差”。
- **发现**：差额来自粒度，不是检索失败——问答对引用到 `###` 小节，而 A 案按 `##` 切块；用块级命中回答“有没有召回对内容”，用节级命中回答“引用粒度够不够细”，两个口径不能混成一个 KPI。
- **修法**：块级保留为 KPI，节级降为参考指标；不为了让 60.7% 好看去改切块，而是把“节级命中不许当失败率报”写进设计文档。
- **证据**：48 块、59 条问答对；层 1 检索 harness 同时输出两个口径；`docs/rag-design.md` §12.11。

## 3. 记忆的三层验证：存储、检索、应用

- **问题**：长期记忆“写进去了”不等于“用上了”。最初让模型自己管理 key，结果一次写成 `report_style_for_workshop_A`、读成 `report_style`，另一次把省略 key 写成字面字符串 `"null"`。
- **发现**：存储/检索层可以靠数据库保证，但应用层不能靠 prompt 劝模型主动召回；两个模型对照都失败，说明不是单一模型能力问题。
- **修法**：方案 A 服务端生成 key、recall 读全部；方案 C 把用户原话直接存、`turn_start` 自动召回进 `long_term_memory`、analysis 结构化输入，CS1 用关键词/顺序/“按您的偏好”语义判分。
- **证据**：CS1 `0826` 一次闭环（9 次调用，`form_gate=0`、`verdict=1`）；481→513 测试；G-17 只标“已缓解”，仍是单样本、依赖模型。

## 4. HITL 的 N-9 探针

- **问题**：LangGraph 的 `interrupt()` 暂停后，怎么保证“人工确认”没有被状态更新绕过？
- **发现**：`aupdate_state` 会把 `snapshot.interrupts` 清空，但 `Command(resume=...)` 仍能恢复；`as_node="confirm_gate"` 会把 update 伪装成节点完成，直接跳过闸门。
- **修法**：pending 只认 `snapshot.interrupts`；`app/` 内禁止 `update_state`（AST 守卫 + 有牙测试）；闸门零副作用，只读 state + `interrupt()`；`approval_id` 用确定性哈希绑定 blocked 调用，resume 体不能改参数。
- **证据**：N-9 语义回归 + 40 条 HITL 测试；HTTP 冒烟 pending → confirm；D-3 再补意图级提案。

## 5. 可观测性的职责分离：Memory 不是 Trace

- **问题**：Agent 已经有 `history` / `tool_inputs`，为什么还要单独做事件层？把事件塞进 State 不是更省事？
- **发现**：State 是“驱动下一轮行为”的结构，事件是“事后归因/审计”的结构；混在一起会让每个节点多写字段、让状态契约和事件契约互相污染，而且 Memory 的 reducer/切片规则会被审计需求带偏。
- **修法**：`TraceStore` 独立、事件不进 State；节点只 `record()`，API 请求结束后批量落 PG；用 ContextVar 按请求隔离；HITL 暂停/恢复记两条 run；记录失败 fail-open。
- **证据**：`agent_runs/agent_events` 两表 + 查询端点；513 passed；真机 10 次冒烟里 D-3 的 `tool_gated(source=proposal)` 与 `tool_executed(execute_approved)` 都能查到。

## 6. 两套存储后端为什么合理

- **问题**：业务数据用 SQLAlchemy + asyncpg，checkpoint 又用 PostgresSaver + psycopg3；为什么不共用一套池、一套表？
- **发现**：checkpoint 的 `checkpoints / checkpoint_writes / checkpoint_blobs`、序列化格式和 `checkpoint_migrations` 是 LangGraph 的内部契约；业务表（设备、告警、工单、run）是我们的领域契约。把 checkpoint 抄进 Alembic 等于维护第二份 schema，LangGraph 一升级就漂移；两个驱动只是同一个 PostgreSQL 的两种访问栈，不是两个数据库。
- **修法**：生产用官方 `AsyncPostgresSaver`，lifespan 管 psycopg 池和 `setup()`；业务表继续 Alembic；测试默认 `MemorySaver`，8 条专项测试连 checkpoint 库（4 M-9 + 4 G-9）；不引入 Redis。
- **证据**：524 passed；真实两进程 8 次调用，第二轮“那台机器”解析成 3 号机；HITL 真机 resume 因 8/8 预算未跑，桩测覆盖 pending；Day 17 并发 confirm 一 200 一 409 `confirmation_in_progress`。


## 7. Query Rewrite（约 30 秒）

- **问题**：多轮对话里「那台机器」这类指代，检索层直接拿去 embedding 会失效，「比正常范围高多少」连设备和机型都没有。
- **发现**：T3 能答对靠的是两条旁路——intent 层已解析出 `device_id`、过滤条件由代码查库确定，query 原文没变；而离线对比里同一条 query 原样检索**进不了 top-5**。还发现 T3 真机 calls=9 与基线一致：模型自己给的 query 已带设备号，规则跳过按设计生效。
- **修法**：在 `search_knowledge` 工具内部加前置改写：规则先判断，设备 ID 明确时跳过；不明确时调一次 LLM，用最近 2 轮 history 消解指代；失败 fail-open 用原 query，结果 cap 200 字符。改写结果落工具返回的 `query_rewrite` 字段，可观测。
- **证据**：12 条新测试（551 passed）；离线对比——「比正常范围高多少」raw 未命中、rewritten 命中压缩机手册 §2（第 5 位）；端到端 T3 verdict=1、49.68 答对，T1 verdict=1 无回归。
- **设计边界**：当 intent 层已经解析出 `device_id` 时，模型给的 query 自带设备锚点，改写器会跳过——这不是 bug，是分层设计的结果。改写器是 intent 层之后的第二道兜底，不是唯一的指代消解层。

### 追问预案

- **追问 A：「改写算不算 Agentic？」**
  不算。它是检索管道内的预处理，不是决策。决策在 executor 选工具，改写发生在工具内部，不在 Agent 的决策路径上。
- **追问 B：「改写带来的额外延迟怎么控？」**
  规则先判断，明确时零成本；不明确时才调一次 LLM（实测 5–15 秒量级）。而且实测发现，intent 层已经解析出 device_id 时改写器会跳过——这是分层的自然结果，不是优化。真正的成本控制是「让不该改写的地方不改写」，不是「让改写更快」。
- **追问 C：「为什么不做成独立的工具或 Agent 节点？」**
  工具内做是单点收口——所有检索类工具都能复用同一个改写器；做成独立 Agent 节点会违反分层（Agent 节点不得执行业务逻辑）。改写的本质是检索前的预处理，属于 RAG 流水线的一部分（AGENTS.md §8 本来就把 Query Rewrite 列为 RAG 第一段）。

## 8. MCP 的职责边界

- **问题**：外部 AI 客户端想直接调用平台能力，怎么接？MCP 是不是"第二套 API"？
- **发现**：MCP 只是**传输与发现协议**（stdio + JSON-RPC 2.0 按行分隔 + initialize/tools/list/tools/call），它不负责业务语义、权限与审计。把它做成第二套业务实现，就会和 Agent 側的工具契约漂移——同一件事两处参数校验、两处错误文案。
- **修法**：MCP 层做成**薄适配器**——工具清单与 `inputSchema` 全部来自 `app.tools.registry`（唯一授权来源），只暴露两个只读、只依赖 `session_factory` 的工具；`tools/call` 走 `resolve()` + 同一份 Pydantic 校验。错误分两层：协议问题回 JSON-RPC error（-32600/-32601/-32602/-32700），工具失败回 `result.isError=true`。stdout 是纯协议流，诊断只走 stderr。
- **证据**：10 条测试（含"stdout 只有 JSON 行"与 AST 打印守卫）；端到端 demo：initialize 握手 → tools/list 恰两个工具 → 真实查库返回 `device_id=3, status=fault, 109.68`，未知工具 `delete_all_devices` 按预期 `-32602`。证据 `evals/results/day23-mcp-20261027.log`。
- **边界**：不做鉴权/审计（适配器不是边界）；不暴露 `search_knowledge`（retriever 建索引与改写调用不适合外部客户端触发）；协议版本固定 2025-06-18。

### 追问预案

- **追问 A：「为什么不用官方 mcp SDK？」**
  本轮方案 B 的硬约束是零新依赖——SDK 会带进 `httpx-sse` / `sse-starlette` / `python-multipart` 三个未安装的传递依赖。而且我们只暴露两个只读工具，SDK 的传输抽象用不上；手写 ~150 行反而能讲清"行分隔、stdout 纯净、两层错误"这些协议细节。若将来要接 Streamable HTTP 或资源/提示词等完整能力，再换 SDK 是替换适配器内部实现，不影响注册表。
- **追问 B：「MCP 暴露了工具，是不是等于绕过了 Agent 的风险闸门？」**
  是——所以白名单只放了两个只读工具，`risk=low`、无副作用；`simulated_device_control` 这类高风险工具不会出现在 `EXPOSED_TOOLS`。真要暴露写操作，必须在 MCP 层之外单独设计审批位（HITL 的 `interrupt()` 依赖 checkpointer，stdio 单会话适配不了），那是另一天的题，当前明确不做。

## 9. Docker 化踩的坑

- **问题**：本地 `python scripts/run_server.py` 跑得好好的，容器里怎么起？一键 `docker compose up` 需要哪些东西齐备？
- **发现**：三个真会咬人的点——① 容器里 `localhost` 指 app 自己，连库必须用服务名 `postgres`（`POSTGRES_HOST` 显式覆盖）；② Windows 上写的 `entrypoint.sh` 若带 CRLF，`sh` 会报 `\r: not found`（Dockerfile 里 `sed -i 's/\r$//'` 兜底）；③ 迁移时机——全新卷不跑 `alembic upgrade head` 时应用能启动、但一查表就报 `relation does not exist`，所以入口脚本里先迁移再 `exec uvicorn`。
- **修法**：单阶段 `python:3.12-slim` 镜像（依赖全是纯 wheel，多阶段无收益）；`.dockerignore` 排除 `.env`（密钥不进镜像层，实测镜像内 `no-env-in-image`）；`entrypoint.sh` 用 `set -e` + 迁移 + `exec`（fail-fast：`upgrade head` 幂等，“已跑过”不是失败，真失败该让容器退出）；compose `depends_on` 等 `pg_isready` healthy；Windows 本地保留 `run_server.py`，容器内直接 uvicorn——两个入口因平台差异刻意不同。
- **证据**：镜像 455MB；`compose up -d` 后 3 秒 `/health=200`；容器内 chat 真机 1 次返回 `device 3 fault/109.68`；`compose down` 后 `ps` 清空；全量 562 passed。构建网络：直连 PyPI 942s 超时 → 清华源一次成功（build arg 切源）。
- **边界**：不做多阶段、不加 Redis/Milvus、不改 app 代码；镜像里带测试依赖（接受）。

### 追问预案

- **追问 A：「为什么迁移放 entrypoint 而不是 compose 里单起一个 migrate 服务？」**
  entrypoint 更小：单容器单入口，`up -d` 一次到位；代价是 app 重启会多跑一次幂等的 `upgrade head`（毫秒级）。独立 migrate 服务更适合多副本/需要“迁移一次、应用多实例”的场景——那时才值得拆，现在只有一个 app 实例。
- **追问 B：「构建网络不通时怎么办？镜像构建依赖外网。」**
  Dockerfile 用 `ARG PIP_INDEX_URL` 把源做成构建参数（默认官方 PyPI），失败时 `--build-arg` 切清华源一次；基础镜像拉取（Docker Hub）与 pip 拉包是两条独立的网络路径，本次前者重试成功、后者切源成功。两条都不通就停，不在构建脚本里偷偷重试多次——构建失败必须显式暴露。
