# -AI-Agent

> **归档说明（2026-12-01）**：本文是 SmartOps-Agent 根目录 README 的完整复制，保留 Day 1–24 的真实演进、设计取舍与翻车记录；文中 `N passed` 均为**当时值**，当前口径以 [number-lockdown.md](number-lockdown.md) 为准。
> 项目的展示版入口见 [README.md](../README.md)。

An enterprise-grade AI Agent for intelligent device operations and maintenance, featuring RAG knowledge retrieval, Tool Calling, fault diagnosis, work-order automation, device control, memory, and observability.
基于 LangGraph 构建面向智能设备运维场景的企业级 AI Agent，通过 RAG、Tool Calling、Memory 和 Human-in-the-loop 实现设备查询、故障诊断、SOP 检索、工单管理、运维报告及高风险设备控制，并结合 PostgreSQL、Redis、Milvus 和 Prometheus/Grafana 构建完整的数据与可观测性体系。

> **⚠️ 上面和下面那张图是目标蓝图，范围大于当前实现。**
> 截至 Day 24（Docker），仓库里真正跑得起来的是：FastAPI 应用工厂与 `/health`、4 个只读设备查询端点、**Agent 聊天端点（`POST /api/v1/agent/chat`，带 `thread_id` 的多轮会话）**、PostgreSQL + SQLAlchemy 2.0 异步数据层、Alembic 迁移与复合索引、模拟数据脚本，**LangGraph Agent 图**（意图识别 → 任务规划 → 风险检查 → 工具执行 → 结果分析，带条件路由、高风险闸门与**多轮记忆**）、**跨轮记忆真机评测**（`evals/`，T1–T4 两轮对照，默认不进 pytest），以及 **RAG 的第一段落地**：`app/rag/`（A 案按 `##` 切块 + 智谱 embedding-3 + 内存余弦检索 + 元数据过滤下推）、8 份合成知识文档（48 块）与 59 条问答对、层 1 检索评测 harness，以及第 4 个只读工具 **`search_knowledge`**（已接进 Agent，`device_type` 过滤由代码查库得到）。**Day 13 再往前一步：工具级 HITL**——第 5 个工具 **`simulated_device_control`**（明确标注的模拟高风险工具）+ `confirm_gate` 的 `interrupt()/Command(resume)` + `POST /api/v1/agent/confirm` / `POST /api/v1/agent/cancel`；**注意它只覆盖工具级闸门，不是意图级 `device_control` 主场景**（见「Day 13」一节的 D-3/G-6）；以及 **长期记忆最小版（Day 14）**：`user_memory` 表（Alembic）+ `remember_preference` / `recall_preference` 两个 low-risk Tool（只存用户原话；`user_id` 从 `AgentState` 的 deps 注入，模型不可伪造；`turn_start` 每轮自动召回进 `long_term_memory` 并结构化注入 analysis）+ `AgentChatRequest.user_id`（会话级；省略继承、显式不同 409；匿名 no-op）。**Day 15：D-3 意图级 HITL + 可观测性中等版**——HITL 图新增 `propose_control`，`device_control` 走“提案 → pending → 人工确认 → 模拟执行”；新增 `agent_runs` / `agent_events` 两张 PG 表与 `GET /api/v1/agent/threads/{thread_id}/runs` / `GET /api/v1/agent/runs/{run_id}` 查询端点。**Day 16 M-9：生产 checkpointer 持久化**——官方 `langgraph-checkpoint-postgres 3.2.0` + `psycopg 3.3.6` + `psycopg-pool 3.3.3`，生产 `AsyncPostgresSaver` 在 FastAPI lifespan 中装配，重启后 history 与 HITL pending 设计上由 PostgreSQL 恢复（桩测 + 2026-10-25 真实两进程验证：8 次调用、第二轮非 404）；测试默认仍 `MemorySaver`（70+ 既有用例不连 checkpoint 库）。**Day 17：并发确认串行化 + 存储层错误矩阵**——生产 `AsyncPostgresSaver` 下 `confirm`/`cancel` 用 PostgreSQL 事务级 advisory lock（`pg_try_advisory_xact_lock(hashtextextended(thread_id, 0))`，经 SQLAlchemy async session 持有）串行化同一 thread，抢锁失败返回 409 `confirmation_in_progress`；聊天路径仍不锁（chat+confirm 竞态登记为 G3-5）。G-9/O-2 用真实 PostgresSaver HTTP 矩阵闭合：未知 thread 404 且无 checkpoint、正常 200 → 无 pending 409 → 删除后 404、confirm/cancel 未知 404、checkpoint DB 故障 500。**Day 18：WorkOrder 只读查询**——第 8 个工具 `query_work_order` + 第 6 个意图 `work_order_query`（设备必填、只读、`unfinished` 与 `active_work_order_count` 同口径）；工具集变更后 R8 全量评测按分段方式闭合（单轮 21 条核心 19/19、跨轮 T1–T4、跨会话 CS1 verdict=1）。**Day 19：节点流 SSE + R5**——新增 `POST /api/v1/agent/chat/stream`（`/chat` 不变），事件 `intent / tool / answer / done`，HITL pending 走流内事件；`assistant_content` 经旁路进入 SSE（不改 State / TraceEvent 负载）；R1 回喂压缩 Day 20 落地。**Day 22：Query Rewrite**——`search_knowledge` 检索前做指代消解（`app/rag/rewrite.py`，规则先判跳过、需要时调一次模型、失败 fail-open，结果 cap 200 字符），工具返回新增 `query_rewrite` 可观测块；12 条新测试、551 passed，离线对比证明「比正常范围高多少？」由未命中变命中。**Day 23：MCP Server（最小可讲版本）**——`mcp_server/` 手动实现 stdio JSON-RPC（零新依赖），把 `get_device_health_summary` 与 `query_work_order` 两个只读工具按 MCP 2025-06-18 暴露给外部 AI 客户端；工具清单与 `inputSchema` 全部来自注册表（唯一授权来源），10 条测试含 stdout 纯净与 AST 打印守卫，端到端 demo 已跑通。**Day 24：Docker 化**——单阶段 `Dockerfile`（python:3.12-slim，镜像 455MB）+ `.dockerignore`（`.env` 不进镜像）+ `entrypoint.sh`（`set -e` → `alembic upgrade head` → `exec uvicorn`）+ compose `app` 服务；`docker compose up -d` 后 3 秒 `/health=200`，容器内 chat 返回真实数据（1 次真机）。
> **尚未实现**：Milvus（检索现在是进程内 `InMemoryRetriever`，接口 `Retriever` 已为替换留好边界）、Reranker、磁盘向量缓存、按文档种类拆分的检索工具（`doc_kind` 元数据）、C 案 `###` 级切块（已正式放弃）、Redis（跨会话/跨进程记忆）、**真实设备的高风险执行闭环**（Day 15 D-3 已把 `device_control` 接到模拟控制工具并走人工确认；`threshold_change` 仍只拦停；真实设备控制仍未实现，见 Day 15 节）、Prometheus/Grafana（Day 15 已有自定义 PG 事件表与查询端点，未接 Prometheus/Grafana）。图中的 `Tool[8 个工具函数]` 目前有 **5 个只读工具 + 1 个高风险模拟控制工具 + 2 个用户偏好工具**（健康摘要、按编号定位设备、按 ID 取档案、知识库检索、工单查询、模拟启停、记住/召回偏好）；LLM 自主选工具与填参在 Day 6 接入，Day 9 的短期记忆是 **LangGraph checkpoint**：Day 9–15 为进程内 `MemorySaver`，Day 16 M-9 起生产改用 `AsyncPostgresSaver`（PostgreSQL），测试默认仍 `MemorySaver`；图里的 `PostgresSaver / MemorySaver / Redis` 已实现前两者，Redis 仍未引入，Day 11 起由 HTTP 端点作为生产调用方（M-9 后生产记忆设计上跨请求、跨进程重启存续；桩测 + 2026-10-25 真实两进程验证已通过，测试进程内）。Day 14 的长期记忆只做**用户偏好最小版**：`user_memory` 是 PostgreSQL 表，不是 Redis；匿名 no-op；无 TTL/删除端点、无鉴权（G-13/G-15/G-16）。
> 请按"规划中"阅读该图，实现进度以下方各 Day 小节为准。

```mermaid
flowchart TD
    User[👤 用户 / Client] -->|HTTP / JSON| API

    subgraph API_Layer[API 层]
        API[FastAPI<br/>Swagger / OpenAPI]
    end

    API --> Agent

    subgraph Agent_Layer[Agent 编排层]
        Agent[LangGraph Agent<br/>意图识别 → 任务规划 → 工具调用]
    end

    Agent --> RAG
    Agent --> Tool
    Agent --> Memory

    subgraph RAG_Cap[RAG 能力]
        RAG[RAG Pipeline<br/>Query理解 → 改写 → Embedding<br/>→ 检索 → 重排 → 上下文拼接]
        Milvus[(Milvus<br/>向量数据库)]
        RAG --> Milvus
    end

    subgraph Tool_Cap[Tool 能力]
        Tool[8 个工具函数<br/>设备查询 / 健康摘要 / 知识检索<br/>工单查询 / 模拟控制 / 偏好记忆]
        Biz[Business Services<br/>Device / Alarm / WorkOrder<br/>Report / Control]
        PG[(PostgreSQL<br/>业务数据)]
        Tool --> Biz
        Biz --> PG
    end

    subgraph Memory_Cap[Memory]
        ShortMem[短期记忆<br/>LangGraph State<br/>PostgresSaver / MemorySaver / Redis]
        LongMem[长期记忆<br/>用户偏好 / 历史工单<br/>Redis + 向量库]
    end

    Agent -.按需调用.-> LLM
    RAG -.按需调用.-> LLM
    Tool -.按需调用.-> LLM

    subgraph LLM_Layer[Shared LLM Resources]
        LLM[Qwen / DeepSeek / OpenAI<br/>意图识别 / Query改写<br/>Tool参数生成 / 最终回答]
    end

    subgraph Cross[横切能力]
        Log[Logging / Trace]
        Prom[Prometheus + Grafana]
        Dock[Docker / Docker Compose]
    end

    style User fill:#e1f5ff
    style API fill:#fff4e1
    style Agent fill:#ffe1f5
    style RAG fill:#e1ffe1
    style Tool fill:#e1ffe1
    style Memory fill:#e1ffe1
    style LLM fill:#f5e1ff
    style Cross fill:#f0f0f0
```

## 快速开始（Day 1-24：项目基础设施 + 数据库层 + 设备查询 API + Agent 地基 + LangGraph 图 + Tool Calling + 可靠性审计 + 评测 + Agent 记忆 + 跨轮评测 + RAG + 工具级 HITL + 长期记忆最小版 + 意图级 HITL + 可观测性 + PostgresSaver 持久化 + 并发确认串行化 + WorkOrder 查询 + 节点流 SSE + R1 回喂压缩 + Query Rewrite + MCP Server + Docker）

### 环境要求

- Python 3.12+（conda 环境：`agentops`）
- Docker Desktop（用于 PostgreSQL）
- Git
- `.env` 对数据库层是可选项：`app/core/config.py` 的默认值即可连上本地 `docker-compose` 起的 PostgreSQL。要用 LLM 则必须提供 `ZHIPUAI_API_KEY`，写在 `.env` 或环境变量里都行——**但环境变量优先级更高，同名时 `.env` 会被覆盖**（见下方「配置」）。

> 当前阶段已完成：FastAPI 基础项目、PostgreSQL + SQLAlchemy 2.0 异步数据库层、Alembic 迁移、5 个核心 Model、枚举与 Schema 校验、Repository/Service 层、模拟数据生成，**4 个只读设备查询 API 端点**（详情 / 分页列表 / 历史数据 / 健康摘要），`device_histories` 的复合索引迁移（Day 3.5），**Agent 地基**（Day 4：`AgentState` 状态契约 + 1 个只读 Tool + 集中式 LLM 初始化封装），**LangGraph Agent 图**（Day 5：6 个节点 + 4 条条件路由 + 高风险闸门；Day 9 增至 8 个节点——每轮头尾加 turn_start / turn_end；Day 13 HITL 图再加 `execute_approved`，共 9 个）+ **Tool Calling**（Day 6：模型选工具、注册表授权、参数校验、有界回环），**Agent 聊天端点**（Day 11：`POST /api/v1/agent/chat`；M-9 起生产由 `AsyncPostgresSaver` 支撑多轮会话，测试默认 `MemorySaver`），**RAG 第一段**（Day 12：`app/rag/` 切块 / 嵌入 / 内存检索 + 元数据过滤，8 份合成知识文档与 59 条问答对，层 1 检索评测 harness，第 4 个只读工具 `search_knowledge` 接进 Agent），以及 **工具级 HITL 第一段**（Day 13：模拟控制工具 + interrupt/resume + confirm/cancel 端点；**Day 15 补上意图级 device_control 主场景**），以及 **长期记忆最小版**（Day 14：`user_memory` 表 + 两个低风险偏好 Tool + 会话级 `user_id`；跨会话记忆，匿名 no-op；未鉴权、无 TTL/删除），以及 **Day 15 的 D-3 + 可观测性**（`device_control` 的“提案→pending→确认→模拟执行” + `agent_runs/agent_events` 两张 PG 表 + runs/events 查询端点；未接 Prometheus/Grafana）。**Day 16 M-9**：生产 checkpointer 从进程内 `MemorySaver` 切到 `AsyncPostgresSaver`（PostgreSQL），`setup()` 自建四张 checkpoint 表；测试默认仍 `MemorySaver`。**Day 17**：`confirm`/`cancel` 加事务级 advisory lock（G-3 部分闭合，G3-5 仍登记）；用真实 PostgresSaver HTTP 矩阵闭合 G-9/O-2（404/409/500）。**Day 18**：第 8 个工具 `query_work_order` + 第 6 个意图 `work_order_query`（设备必填、只读）；工具集变更后 R8 全量评测按分段方式闭合（单轮 21 条核心 19/19、跨轮 T1–T4、跨会话 CS1 verdict=1）。**Day 19**：新增 `POST /api/v1/agent/chat/stream`（SSE，`/chat` 五项 JSON 不变），事件为 `intent / tool / answer / done`，HITL pending 发 `pending_confirmation` 事件；R5 的 `assistant_content` 在 SSE 层落地（State 与 TraceEvent 负载均未改）；**Day 20**：R1 回喂压缩落地——`_to_tool_messages` 单出口 2000 字符截断（尾缀标原长、按字符计），`analysis` 仍读全量。**Day 22**：Query Rewrite 落地——`search_knowledge` 工具内前置改写（规则先判 `explicit_device_id`/`explicit_device_type`/`no_history` 跳过，LLM 改写 fail-open、cap 200 字符），`query_rewrite` 随工具返回，`app/rag` 经注入的 `complete()` 调模型、不 import `app.core`。**Day 23**：新增 `mcp_server/`（stdio JSON-RPC 适配器，协议 2025-06-18）与 `scripts/mcp_client_demo.py`；只暴露两个只读工具，不改注册表、不碰 Agent/State、不做鉴权。**Day 24**：Docker 化——单阶段镜像 + compose `app` 服务 + 启动时 fail-fast 迁移；`POSTGRES_HOST=postgres` 由 compose 显式覆盖，Windows 本地仍用 `run_server.py`、容器内直接 uvicorn。
> 分层为 `API → Agent → Tool → Service → Repository → Database`。图的入口是 `app.agent.graph.build_agent_graph(llm=..., session_factory=..., retriever_provider=...)`，生产调用点在 `app/api/deps.py` 的组合根（Day 11 起由 `POST /api/v1/agent/chat` 暴露；此前"不为展示效果硬接聊天接口"的守卫已按决策变更翻新，见 `tests/test_agent_graph.py` 的路由表断言）。`device_service.get_device_health_summary()` 按"参数简单、返回结构稳定、不返回 ORM"设计，已被 `app/tools/device_tools.py` 包装成 Agent 可用的 Tool。
> **RAG 的依赖方向与业务层隔开**：`app/rag/` 不 import `app.core` / `app.services` / `app.agent` / `app.tools`（有一条 AST 守卫逐模块钉住，见 `tests/test_rag_retriever.py`），所以嵌入配置一律由组合根显式注入；`search_knowledge` 这个 Tool 同时接 `app.rag`（检索）与 `app.services.device_service`（查机型），是 AGENTS.md §4 第 3、7 条的交汇点。

### 安装

```bash
conda activate agentops
pip install -r requirements.txt
```

M-9 新增三条单列依赖：`langgraph-checkpoint-postgres>=3.2`、`psycopg[binary]>=3.3`、`psycopg-pool>=3.3`。psycopg3 与 SQLAlchemy 的 asyncpg 是两套驱动栈，不能共用 `database_url` 或 SQLAlchemy 连接池；生产 checkpoint 的 DSN 由 `Settings.postgres_conninfo` 单独构造。

### 配置

```bash
copy .env.example .env   # Windows；按需修改配置项
```

| 变量 | 默认值 | 说明 |
|---|---|---|
| `APP_NAME` | `SmartOps-Agent` | 应用名称 |
| `VERSION` | `0.1.0` | 版本号 |
| `DEBUG` | `false` | 调试模式 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `PORT` | `8000` | 监听端口 |
| `POSTGRES_HOST` | `localhost` | PostgreSQL 主机 |
| `POSTGRES_PORT` | `5432` | PostgreSQL 端口 |
| `POSTGRES_USER` | `smartops` | 数据库用户 |
| `POSTGRES_PASSWORD` | `smartops_dev` | 数据库密码 |
| `POSTGRES_DB` | `smartops` | 数据库名称 |
| `POSTGRES_TEST_DB` | `smartops_test` | 测试数据库名称 |
| `LLM_MODEL` | `glm-4.6v` | LLM 模型名；由 `build_agent_graph()` 消费（调用处可用 `model=` 覆盖）。Day 14 改默认值；方案 C 的 CS1 已用该模型真机跑通（单样本） |
| `ZHIPUAI_API_KEY` | *（无默认值 = 未配置）* | 智谱 API Key，`SecretStr` 类型；缺失或空串时 `get_llm()` 抛 `LLMConfigError` |
| `ZHIPUAI_API_BASE` | `https://open.bigmodel.cn/api/paas/v4` | OpenAI-compatible 端点 |
| `EMBEDDING_MODEL` | `embedding-3` | Day 12 RAG 嵌入模型；与 chat **共用上面那把 Key 和那个 base**（兼容端点下的两个路径，不新增凭据） |
| `EMBEDDING_DIMENSIONS` | `1024` | 向量维度；`gt=0`。定 1024 而不是厂商默认 2048 的理由与重估触发条件见 `docs/rag-design.md` §12.5——**换维度必须重建全库**，混了维度的向量要么当场 raise（维度守卫），要么更糟：余弦仍可算、结果仍可看、只有质量悄悄坏 |

关于 `.env` 的三个已知坑，配置不生效时按这个顺序排查：

1. **优先级**：pydantic-settings 里**环境变量 > `.env`**。如果 `ZHIPUAI_API_KEY` 已经设进 Windows 的用户/系统级环境变量，改 `.env` 不会有任何效果，`get_settings()` 拿到的仍是环境变量那个值。轮换 Key 后只更新 `.env` 却依旧 401，多半是这个原因。
2. **工作目录**：`Settings` 里写的是 `env_file=".env"`（相对路径）。只有从仓库根目录启动才会读到它；在 `app/`、`scripts/` 等子目录下起 `uvicorn` / `alembic` / `pytest`，`.env` 会**静默不加载**，且不报错（`extra="ignore"`）。
3. **空串不等于未配置**：`.env` 里写 `ZHIPUAI_API_KEY=`（留空）会被解析成 `SecretStr("")` 而不是 `None`。`get_llm()` 对两者一律拒绝——放出去一个必然 401 的客户端比当场报错更难定位。

密钥不要提交：`.gitignore` 第 9 行的 `.env` 模式没有前导斜杠，因此**任意层级**的 `.env` 都被忽略（`app/.env` 之类同理），也不要往 `.env.example` 里写真实值。

### 启动数据库

```bash
docker-compose up -d
```

等待 PostgreSQL 健康检查通过（约 10-30 秒）：

```bash
docker-compose ps
```

### 数据库迁移

```bash
alembic upgrade head
```

注意：Alembic 只建业务表；M-9 的四张 checkpoint 表（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations`）由应用启动时 `AsyncPostgresSaver.setup()` 创建，不在 `alembic upgrade head` 里。

### 数据库性能优化与迁移验证（Day 3.5）

#### 复合索引 `idx_device_histories_device_timestamp`

迁移文件 `alembic/versions/6de0ed8a7bba_add_device_history_query_index.py`
（`revision = 6de0ed8a7bba`，`down_revision = 257f01981ed6`）新增一个索引：

```sql
CREATE INDEX idx_device_histories_device_timestamp
    ON public.device_histories USING btree (device_id, "timestamp" DESC);
```

优化对象是 `app/repositories/device_history_repo.py` 中两个同形状查询：

```sql
WHERE device_id = ?
ORDER BY timestamp DESC
[LIMIT ?]
```

即 `get_history_by_device()`（设备历史端点）与 `get_latest_history()`（健康摘要的
`latest_temperature` / `latest_pressure` 依赖它）。

收益：

- **消除排序节点**。`device_histories` 原先只有两个单列索引
  （`ix_device_histories_device_id`、`ix_device_histories_timestamp`），走前者必须把该设备
  全部历史取出后再 `Sort`。复合索引直接按 `(device_id, timestamp DESC)` 有序，计划里不再出现 Sort。
- **减少无效扫描**。走 `timestamp` 索引倒着扫再过滤 `device_id` 时，代价与**设备数量**成正比
  （每匹配一条要跳过约"设备数"行）；复合索引让扫描量固定在 `LIMIT` 上。
- 因此历史查询与 latest reading 查询都受益，且设备规模越大收益越明显。

实测对照（`smartops_migrate_test`，30 台设备按分钟均匀交错的 204,500 行，
`EXPLAIN (ANALYZE, BUFFERS)`，未修改任何 planner 配置）：

| 查询 | 有复合索引 | 无复合索引 |
|---|---|---|
| `LIMIT 10` | 5 buffers / 0.081 ms，扫描 10 行 | 253 buffers / 0.124 ms，`Rows Removed by Filter: 248` |
| `LIMIT 500` | 117 buffers / 0.244 ms，扫描 500 行 | 4,856 buffers / 1.806 ms，`Rows Removed by Filter: 14,472` |

在与开发库相同的数据量（4500 行 / 每设备约 150 行）下也已复测：planner 同样自然选中该索引，
扫描行数从 150 降到 10，`Sort` 节点消失。上述测量全部在 `smartops_migrate_test` 上完成，
开发库 `smartops` 未被建索引、未被迁移。

> 造验证数据时注意：若把大量行都塞给同一台设备，等于让它垄断最近时间区间，
> planner 会改走 `timestamp` 反向扫描而完全不碰新索引——那看起来像"索引无效"，
> 实为数据分布偏袒了备选路径。

#### 迁移可逆性验证

`smartops_migrate_test` 是**独立的迁移验证库**，不承载业务代码，也不参与 pytest：
测试库 `smartops_test` 的表由 `Base.metadata.create_all` 建立、不含 `alembic_version`，
无法用来验证迁移。该库由 `scripts/ensure_test_db.py`（幂等、只创建不删除）建出并长期保留。

验证流程与结论（**均已在该库上真实执行通过**）：

| 步骤 | 结果 |
|---|---|
| `alembic upgrade head`（从空库重放全链） | `ff2fe8269d05` → `257f01981ed6` → `6de0ed8a7bba` 全部成功 |
| 检查 `pg_indexes.indexdef` | 含 `device_id` 与 `"timestamp" DESC`，顺序与方向正确 |
| `alembic downgrade -1` | 只执行 `6de0ed8a7bba → 257f01981ed6`；本索引消失，其余 3 个索引、5 个 `ck_*` 约束、3 个外键、列默认值、5 张表全部完好 |
| 再次 `alembic upgrade head` | 索引重建，`indexdef` 与第一次**逐字节一致**（可重放） |

⚠️ `alembic/env.py` 默认把 `sqlalchemy.url` 指向**开发库 `smartops`**。要在其他库上跑迁移，
须给每条命令加环境变量前缀（**不要用 `export`**——`docker-compose.yml` 也读 `POSTGRES_DB`，
它在那里的含义是"容器初始化建哪个库"）：

```bash
POSTGRES_DB=smartops_migrate_test alembic upgrade head
POSTGRES_DB=smartops_migrate_test alembic downgrade -1
```

迁移的可逆性也可以在不连库的情况下先检查 SQL：

```bash
POSTGRES_DB=smartops_migrate_test alembic upgrade 257f01981ed6:6de0ed8a7bba --sql
POSTGRES_DB=smartops_migrate_test alembic downgrade 6de0ed8a7bba:257f01981ed6 --sql
```

#### `alembic check` 已知误报（重要）

`idx_device_histories_device_timestamp` 属于**数据库优化层**，刻意**没有**写进 ORM metadata
（`app/models/device_history.py` 里没有对应的 `Index` / `__table_args__`）。

因此执行 `alembic check` 或使用 `--autogenerate` 时，会报告：

```
Detected removed index 'idx_device_histories_device_timestamp' on 'device_histories'
New upgrade operations detected: [('remove_index', ...)]
```

**这是已知误报，不是真实的 schema 漂移。** 不要据此自动生成 `drop_index` 迁移——
那会删掉一个有意存在的性能索引。此警告也已写进该迁移文件的 `upgrade()` 注释里。

Day 16 M-9 后又多一个同类来源：`AsyncPostgresSaver.setup()` 自建的 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations` 不在 `Base.metadata` 里。若 `alembic check` / `--autogenerate` 把它们列为额外表，**同样不要生成 `drop_table`**——它们是 LangGraph 的 checkpoint 表，由包自己的 `checkpoint_migrations` 管理，详见 [docs/postgres-checkpointer-design.md](../docs/postgres-checkpointer-design.md) §4。除这两个来源（性能索引 + checkpoint 四表）外，存量迁移链与 `Base.metadata` 的其余部分保持对齐。

连带影响：测试库 `smartops_test` 由 `create_all` 建表，**不会带上这个索引**，
所以任何依赖索引的 `EXPLAIN` 验证只能在由迁移建出的库（如 `smartops_migrate_test`）上做。

### 初始化模拟数据

同一份脚本在 Windows CMD 与 Git Bash 下的 `PYTHONPATH` 写法不同（脚本需要从仓库根导入 `app` 包）：

Windows CMD：

```bat
set PYTHONPATH=.
python scripts/init_data.py
```

Git Bash / POSIX shell：

```bash
PYTHONPATH=. python scripts/init_data.py
```

要在迁移验证库上复现 EXPLAIN 场景，把库名一并指定（不污染开发库）：

```bash
PYTHONPATH=. POSTGRES_DB=smartops_migrate_test python scripts/init_data.py
```

这将创建：
- 30 台设备（A-001 到 A-030）
- 每台设备 150 条历史记录（共 4500 条）
- 报警记录（warning/fault 设备）
- 15-20 个工单

> `scripts/init_data.py` 不调用 `random.seed()`，因此告警数与工单数**每次运行都不同**
> （例如开发库 61 条告警、验证库 45 条），只有设备数与历史条数是确定的。

### 运行

> **⚠️ Windows 启动必须用 `python scripts/run_server.py`。**
> 不要直接用 `uvicorn app.main:app`：uvicorn 0.54 在 Windows 会显式选
> `ProactorEventLoop`，psycopg3 不接受它，lifespan 会**立即抛 `RuntimeError`**（不是等 30 秒）。
> 脚本设置 policy 并传入自定义 `loop=`；这是本仓库在 Windows 上的唯一生产启动入口。

Windows（本仓库开发环境）必须用脚本启动：

```bash
python scripts/run_server.py
```

原因：M-9 的 `AsyncPostgresSaver` 走 psycopg3 异步连接，psycopg 不支持 Windows 默认的 `ProactorEventLoop`。`scripts/run_server.py` 设置 `WindowsSelectorEventLoopPolicy`，并给 `uvicorn.run` 传入自定义 `loop="scripts.run_server:selector_loop_factory"`——**只设 policy 不够**，uvicorn 0.54 在 Windows 上会显式返回 `ProactorEventLoop`。直接运行 `uvicorn app.main:app` 会在 lifespan 启动阶段立即抛出 `RuntimeError`（提示改用 `scripts/run_server.py` 或 `WindowsSelectorEventLoopPolicy`）；请用脚本启动，不要等 PoolTimeout。脚本当前固定 `reload=False`。

Linux / macOS（事件循环默认是 Selector/Epoll）可直接：

```bash
uvicorn app.main:app --reload
```

启动即执行 `AsyncPostgresSaver.setup()`；连接失败或建表失败会让应用启动失败（fail-closed），不会静默退回 `MemorySaver`。

### API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，返回 `{"status": "ok", "app_name": ..., "version": ...}` |
| GET | `/api/v1/devices` | 设备分页列表 |
| GET | `/api/v1/devices/{device_id}` | 设备详情 |
| GET | `/api/v1/devices/{device_id}/history` | 设备历史数据（按 `timestamp` 倒序） |
| GET | `/api/v1/devices/{device_id}/health-summary` | 设备健康摘要 |
| POST | `/api/v1/agent/chat` | Agent 聊天（多轮会话：不带 `thread_id` 开新会话，带则续用；有 pending 时 409；M-9 后已 checkpoint 的 thread 设计上可在进程重启后继续，桩测 + 真实两进程已验证） |
| POST | `/api/v1/agent/chat/stream` | Day 19：节点流 SSE（`text/event-stream`）；事件 `intent / tool / answer / done`，HITL pending 为 `pending_confirmation` 事件；`answer` 事件载荷与 `/chat` 五项同形；`/chat` 契约不变 |
| POST | `/api/v1/agent/confirm` | HITL：确认/拒绝一条待确认调用（N-7 B） |
| POST | `/api/v1/agent/cancel` | HITL：显式取消一条待确认调用（N-7 B） |
| GET | `/api/v1/agent/threads/{thread_id}/runs` | Day 15：某会话的 run 列表（分页；run 表中没有记录的 thread 返回空列表，**不是** checkpoint 不存在） |
| GET | `/api/v1/agent/runs/{run_id}` | Day 15：单次 run 详情 + 按 seq 升序的事件流 |
| GET | `/docs` | Swagger UI（FastAPI 内置） |

Day 15 的 run 查询**不改变** chat/confirm/cancel 的响应；每次真实图调用后记录一条 run（HITL pending 记 `paused`，resume 记另一条 `ok`/`failed`，用 `thread_id` 关联）。已实现事件：`llm_call` / `tool_requested` / `tool_gated` / `tool_executed`；D-3 提案的 `tool_gated` 带 `payload.source="proposal"`。run_id 不回显到 chat 响应，客户端用 thread 列表端点发现。

参数与返回契约：

| 端点 | 入参 | 返回 |
|---|---|---|
| `/api/v1/devices` | `page`（≥1，默认 1）、`page_size`（1–100，默认 20）、`status`（可选，`normal`/`warning`/`fault`） | `{items, total, page, page_size}`；`items` 按 `Device.id` 升序，保证翻页不重不漏 |
| `/api/v1/devices/{id}` | `device_id`（路径，≥1） | `id, device_code, name, type, location, status, created_at, updated_at` |
| `/api/v1/devices/{id}/history` | `device_id`（≥1）、`limit`（1–500，默认 100） | `[{timestamp, temperature, pressure, status}]`，最近 N 条 |
| `/api/v1/devices/{id}/health-summary` | `device_id`（≥1） | `device_id, status, latest_temperature, latest_pressure, recent_alarm_count, active_work_order_count` |
| `/api/v1/agent/chat` | `message`（1–2000 字符）、`thread_id`（可选，`^[A-Za-z0-9_-]{1,64}$`）、`user_id`（可选，1–64 字符，缺省匿名；Day 14） | `{thread_id, answer, answer_status, errors, pending_confirmation}`；**响应恒回 `thread_id`**，不回显 `user_id`；客户端下一轮原样带回 thread_id，省略 user_id 继承会话、显式不同返回 `409 user_id_mismatch`；正常 `answer_status` = "本轮 `errors` 为空且 `answer` 非空 → `ok`，否则 `failed`"；暂停时 `answer=null`、`answer_status="pending_confirmation"`、`pending_confirmation` 带审批明细 |
| `/api/v1/agent/chat/stream` | 与 `/chat` 相同请求体 | `text/event-stream`；每块 `event: <type>\ndata: <json>\n\n`。正常事件：`intent`（`thread_id/intent/device_id/assistant_content`）、`tool`（`thread_id/node/tool/status/round/call_id/assistant_content`）、`answer`（与 `/chat` 五项同形的完整响应）、`done`（`thread_id/answer_status`）。HITL pending：`pending_confirmation` + `done`，**不返回 409**。不转发 `observations` / `tool_inputs` / 完整工具结果；不支持断线续传（S-13） |
| `/api/v1/agent/confirm` | `{thread_id, approval_id, approved: bool, operator?, comment?}` | 与 chat 相同响应（`pending_confirmation=null`，`answer_status` 为 `ok`/`failed`）；无 pending 或 `approval_id` 不匹配 → `409` |
| `/api/v1/agent/cancel` | `{thread_id, approval_id, reason?}` | 同上；内部走 `decision="cancel"` 的 resume |

`/api/v1/agent/chat` 的错误语义：`thread_id` 格式非法 → `422`；`thread_id` 合法但**从未写入过 checkpoint** → `404 {"detail": "Session not found: <id>"}`（客户端应重发一条**不带** `thread_id` 的请求开新会话）。**M-9 后 404 的含义收窄**：按 M-9 设计，进程重启前已成功跑过至少一轮的 thread 会从 PostgreSQL 恢复，不再因重启而 404（桩测 + 真实两进程验证）；只有从未产生 checkpoint 的 thread 才 404（首次切到 `PostgresSaver` 时，旧 `MemorySaver` 里的 thread 无法迁移，同样表现为 404）。checkpoint 表被清空后重启，`setup()` 会重建空表、旧 thread 变 404；运行中丢表或数据库不可用则查询失败或启动失败（5xx/启动失败），不是 404，也不能由 404 反推业务状态。`ZHIPUAI_API_KEY` 未配置 → `503`（懒构图：`/health` 不受影响，补上 Key 即自愈）；图中的失败（意图识别失败、工具参数被拒等）**不是** HTTP 错误——仍 `200`，原因在 `errors` 里、`answer_status="failed"`。

HITL 的错误语义：线程有 pending 时再发 chat → `409`，body 的 `detail` 带 `code="confirmation_pending"` 与完整的 `pending_confirmation`（这样响应丢失后还能恢复）；confirm/cancel 在没有 pending 或 `approval_id` 不匹配时 → `409`；恢复后仍有 pending（不变量破坏）→ `500`。**没有鉴权前，`thread_id` 就是访问凭据，也是高风险操作的批准凭据**——真实部署前必须先有鉴权（N-6）。同一 `thread_id` 的并发请求今天不承诺串行安全；HITL 明确不做会话级锁（N-4，见 Day 13 节）。

Day 14 的 `user_id` 错误语义：开新会话时写入；续会话省略则继承 checkpoint，显式相同放行，显式不同（含 stored `None` 与显式值）→ `409 user_id_mismatch`，且不调用图。`user_id` 是客户端自报、未鉴权（G-13）；匿名会话为 `None`，两个记忆 Tool no-op，不建 anonymous 共享桶（G-16）。

错误语义：

- 设备不存在 → `404 {"detail": "Device not found: <id>"}`（由 `app/core/exceptions.py` 的 `DeviceNotFoundError` 经 `app/api/error_handlers.py` 翻译）；
- 参数越界 / 非法枚举 → FastAPI 标准 `422`；
- 未预期异常 → `500 {"detail": "Internal server error"}`，固定文案，原始异常只进服务端日志，响应体不含 DSN 或凭据。

`recent_alarm_count` 统计最近 30 天的告警，`active_work_order_count` 统计 `status != completed` 的工单；设备尚无读数时 `latest_temperature` / `latest_pressure` 返回 `null`，不用 `0.0` 冒充"读数为零"。

#### 演示路径

```bash
# 分页列表（第 1 页 3 条）
curl "http://127.0.0.1:8000/api/v1/devices?page=1&page_size=3"

# 只看故障设备
curl "http://127.0.0.1:8000/api/v1/devices?status=fault"

# 设备详情 / 最近 5 条历史 / 健康摘要
curl http://127.0.0.1:8000/api/v1/devices/3
curl "http://127.0.0.1:8000/api/v1/devices/3/history?limit=5"
curl http://127.0.0.1:8000/api/v1/devices/3/health-summary

# 不存在的设备 → 404；page_size=101 → 422
curl http://127.0.0.1:8000/api/v1/devices/999999
curl "http://127.0.0.1:8000/api/v1/devices?page_size=101"
```

Agent 聊天（需要 `ZHIPUAI_API_KEY`；不带 `thread_id` 开新会话，响应回显的 `thread_id` 原样带回即为续轮）：

```bash
# 第一轮：开新会话
curl -X POST http://127.0.0.1:8000/api/v1/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "3 号机现在健康吗？"}'

# 第二轮：带上第一轮响应里的 thread_id，模型能接着上一轮聊
curl -X POST http://127.0.0.1:8000/api/v1/agent/chat \
  -H "Content-Type: application/json" \
  -d '{"message": "它最近有告警吗？", "thread_id": "<上一轮响应的 thread_id>"}'
```

健康摘要示例（`id=3`，数据可用 `scripts/init_data.py` 播种后复现）：

```json
{
  "device_id": 3,
  "status": "fault",
  "latest_temperature": 109.68,
  "latest_pressure": 2.47,
  "recent_alarm_count": 6,
  "active_work_order_count": 1
}
```

### Agent 地基（Day 4：State / Tool / LLM 封装）

**这一节只做地基，没有做 Agent。**（这句描述 Day 4 当时的边界：`app/agent/` 当时没有 LangGraph 图、没有节点、没有条件路由，也没有对外的聊天端点——图在 Day 5 落地，聊天端点在 Day 11 落地。）落地的四件东西都可以被独立测试：

| 文件 | 作用 | 关键约束 |
|---|---|---|
| `app/agent/state.py` | `AgentState`（`TypedDict`）+ `new_agent_state()` | import 白名单精确列举（`typing` + `operator`），不绑任何框架类型；各 list 每次新建，避免多次运行共享同一个可变 list（Day 14 起 16 个字段，含会话级 `user_id` + `long_term_memory`） |
| `app/agent/prompts.py` | `INTENT_/TOOL_/ANALYSIS_` 三个专用提示词 | 职责与限制集中一处，节点内不拼接长文本；原 `SYSTEM_PROMPT` 零消费者，已于 Day 8 有意删除（见后文） |
| `app/tools/device_tools.py` | `get_device_health_summary_tool(device_id, session_factory)` | 只调 `device_service`；返回 JSON 安全的 `dict`，不外泄 ORM；`session_factory` **必填无默认值**；**不做入参校验** |
| `app/core/llm.py` | `get_llm()` + `LLMConfigError` | 全项目唯一的模型客户端初始化点；`openai` 在函数体内**延迟导入**；异常消息不含密钥与连接信息 |

两条最容易被追问的设计决定：

- **`session_factory` 为什么不给默认值**：默认指向 `app/core/database.py` 的全局工厂，忘记注入的调用会**静默读写开发库**，而且测试照样全绿——这类错误看不出来。改成必填后，漏传直接 `TypeError`，实测两个参数都是 REQUIRED、导入 Tool 模块后开发库 engine 的连接数为 0。
  需要知道边界：`Base` 仍住在 `app/core/database.py`，`Tool → Service → Model` 的链条会间接 import 到那个全局 engine；SQLAlchemy 是惰性建连，所以"对象被构造"不等于"连上了库"。要彻底断开得把 `Base` 拆成独立模块，属于另一项重构。
- **Tool 为什么不校验 `device_id`**：入参校验归调用方（未来的 Agent 参数解析、或 API Schema）。`device_id=0/-1` 会一路走到 Service，由 `get_device_or_raise` 抛 `DeviceNotFoundError`。测试用"异常类型必须是 `DeviceNotFoundError` 而不是 `ValidationError`"来锁这一层归属——断言异常类型，就等于断言校验发生在哪一层。

前置依赖与未覆盖项（诚实列出）：

```bash
conda activate agentops
pip install -r requirements.txt   # Day 4 起需要 openai>=1.40，Day 5 起需要 langgraph>=1.2
```

Day 4 当时留下的三个缺口，现在的状态：

- ~~`openai` 未安装~~ → Day 5 已安装（实测 `openai==3.29.0`、`langgraph==1.2.15`）。
- ~~`get_llm()` 真实返回 SDK 客户端的路径未实测~~ → Day 5 已用真 Key 做过端到端冒烟（见「Agent 图」一节），但**它仍不在 pytest 里**：测试只吃注入的桩客户端，一次网都不出。
- ~~`LLM_MODEL` 尚无消费方~~ → 现在由 `build_agent_graph()` 读取。
- `requirements.txt` 用的是下限（`>=`）而不是锁版本；要可复现的部署还需 `pip freeze` 出一份锁定清单，本项目暂未做。

`get_llm()` 的行为是 **fail closed**：`ZHIPUAI_API_KEY` 缺失或为空串都抛 `LLMConfigError`，绝不构造一个必然 401 的客户端。空串也要拦，是因为 `.env` 里留空的 `KEY=` 会被解析成 `SecretStr("")` 而非 `None`。

### Agent 图（Day 5：LangGraph 条件路由与风险闸门）

入口只有一个：

```python
from app.agent.graph import build_agent_graph
from app.agent.state import new_agent_state

graph = build_agent_graph(llm=get_llm(), session_factory=async_session)
state = await graph.ainvoke(new_agent_state("3 号机现在健康吗"))
print(state["final_answer"])
```

`llm` 与 `session_factory` **都必填、无默认值**，理由与 Day 4 的 Tool 层同一条：给了默认值，忘记注入的调用会静默用上真实模型和开发库，而测试照样全绿。

图的形状（**不是固定链**，每个岔口都由 state 决定）：

```
START            → turn_start              # 每轮入口：6 个单轮字段归零 + long_term_memory 刷新 + 回合边界重算（Day 9/14）
turn_start       → intent
intent     → { planner | analysis }        # 意图未识别 → 直接 analysis 澄清
planner    → { risk_check | analysis }     # plan 为空 → 不执行
risk_check → { executor | confirm_gate }    # risk_level=high → 闸门，不进 executor
executor   → { executor | confirm_gate | analysis }   # Day 6 回环，受 MAX_TOOL_ROUNDS 约束
confirm_gate     → analysis
analysis         → turn_end                # 每轮出口：本轮问答入册 history（Day 9）
turn_end         → END
```

| 节点 | 用 LLM | 依据 | 写入 |
|---|---|---|---|
| `turn_start` | ❌ | 每轮入口：6 个单轮字段归零 + `long_term_memory` 刷新 + `turn_boundaries` 重算 | `intent`→None 等 6 字段, `long_term_memory`, `turn_boundaries` |
| `intent` | ✅ | 模型输出必须是白名单内的意图 + 数字 `device_id`；有历史时附最近 5 轮问答 | `intent`, `device_id`, `errors` |
| `planner` | ❌ 规则查表 | 意图 → 执行许可（`plan` 空 = 不执行工具） | `plan`, `errors` |
| `risk_check` | ❌ | 只读意图 → `low`；`device_control` / `threshold_change` → `high` | `risk_level` |
| `executor` | ✅ | 模型从注册表选工具；resolve → risk → 参数校验 → 执行（Day 6 起） | `tool_round`, `tool_calls`, `tool_inputs`, `observations`, `errors`, `risk_level` |
| `confirm_gate` | ❌ | 高风险拦停：**不建会话、不调工具**，只留一条说明 | `observations` |
| `analysis` | ✅ | 把**本轮切片**的 `observations` + `errors`、最近 5 轮 history 与 `long_term_memory` 交给模型总结 | `final_answer`, `errors` |
| `turn_end` | ❌ | 每轮出口：本轮问答入册 `history`（唯一 reducer 字段，只返回增量） | `history` |

四条设计决定，都是被实测逼出来的：

- **Risk Check 放在 executor 之前**。AGENTS.md §5 的示意图把它画在结果分析之后，但同文件 §7 要求高风险走 `Risk Check → Human Confirmation → Tool`。只有放在执行前才可能拦得住，故取安全侧解释。拦截有**两道独立的门**：路由把高风险带去闸门，而 `TOOL_BY_STEP` 里根本没有高风险条目——就算路由写错也执行不了。
- **节点用覆盖式写 state，不用 LangGraph 的 reducer**。实测无 reducer 的字段是"最后写入者胜"，节点返回 `state["observations"] + [x]` 即可；`Annotated[list, add]` 那套追加语义会让"节点该返回什么"变成隐式约定，写重复了不报错、只累加。（Day 9 的唯一例外：跨轮累积的 `history` 用 `operator.add` reducer、写入方只返回增量——"一个字段一种风格"由测试白名单钉住，见 `test_history_is_the_only_reducer_field`。）
- **节点用 `state.get(...)` 而不是 `state[...]`**。实测输入缺字段时 LangGraph 不补默认值，直接 `KeyError`。
- **写往未声明通道的数据会被静默丢弃**。把 `observations` 拼错一个字母不报错，只让数据消失。所以有一条用例断言"跑完的键集合恰好等于 `AgentState` 声明的集合"，把这类静默丢失变成可见失败。

错误处理遵循"不崩、不猜、留痕"：模型输出不是 JSON、意图不在白名单、Tool 抛领域异常，一律写进 `state["errors"]` 并让路由改道，`final_answer` 仍会生成。`errors` 里**只记异常类型名，不记 `str(exc)`**——SDK 与驱动的错误文本可能带连接信息。`confirm_gate` 只能拦停并说明，**不能恢复执行**：真正"暂停等人工确认后继续"需要 `interrupt()` + checkpointer，属 Phase 8。

#### 冒烟证据（真 Key、真库，只读）

```
Q「3 号机现在健康状态怎么样」→ intent=device_health_summary, device_id=3, risk=low
  tool_calls=[get_device_health_summary]，observation 含 status=fault / 109.68 / 2.47（2.49s）
Q「帮我把 5 号机组重新启动一下」→ intent=device_control, device_id=5, risk=high
  plan=[device_control]，tool_calls=[]，observations 记录"已被风险检查拦下…本轮未调用任何工具"（1.17s）
```
第二条的关键是 `tool_calls == []`：停机请求被分类为高风险后，**没有任何工具被调用**。随后独立请求 `GET /api/v1/devices/3/health-summary` 得到与 Agent observation 逐字一致的 JSON，证明模型的中文总结是忠实转述而非编造数字——光看模型自述不算证据。

Day 5 当时**没有**做的事：LLM 自主选工具与填参、按 `device_code` 查询、意图准确率评测、任何 HTTP 端点。前三项已分别在 Day 6 / Day 8 落地（见下一节与评测小节），HTTP 端点在 Day 11 落地（`POST /api/v1/agent/chat`，见 API 一节）。

### Tool Calling（Day 6：模型选工具，注册表授权）

Day 5 的 executor 按 `plan` 里的步骤名查表执行；Day 6 起**由模型决定调哪个工具、传什么参数**，而系统负责"能不能调、参数算不算数"。

授权链只有一条，顺序不能换：

```
模型给出 tool_calls
  → resolve(name) 查注册表        不在表里 = 未注册，判高风险，不执行
  → spec.risk 判风险              high = 拒绝执行，判高风险
  → json.loads(arguments)         解析失败 = 参数不合法
  → params_model.model_validate   校验失败 = 记 REJECTED，把字段级原因回喂给模型
  → spec.fn(**params, session_factory=...)   只有全过才真执行
```

**`app/tools/registry.py` 是唯一授权来源**：`ToolSpec(name, description, params_model, fn, risk)`，发给模型的 JSON Schema 由 `params_model.model_json_schema()` 自动导出。Day 5 的 `TOOL_BY_STEP` 已删除——授权清单存在两份的漂移方向是可预期的，而且必然是"新工具加进了执行表、忘了加进校验表"。

**两个 Tool，都是只读**（Day 8 第四轮又加了第三个：`get_device_profile`，仍是只读）：

| 名称 | 参数 | 作用 |
|---|---|---|
| `get_device_health_summary` | `device_id: int (≥1)` | 状态、最新温度/压力、近 30 天告警数、未完成工单数 |
| `get_device_by_code` | `device_code: str (1..20)` | 按编号定位设备，返回它的数字 `id` |

第二个 Tool 带来 Day 5 做不到的能力：**多步链**。"A-007 怎么样" 现在会被模型拆成 `get_device_by_code` → 拿 `device_id` → `get_device_health_summary`，三步走完。为此 `plan` 的语义收窄成**执行许可标记**（Day 5 是"没有数字 ID 就拒绝执行"，现在缺 ID 不再是拒绝理由，模型自己会去换）。

**回环有两个上限，而且必须有两个**：

- `MAX_TOOL_ROUNDS = 4`：硬轮数。
- **连续两轮都没能成功执行任何工具 → 立即停**，不再给第三次机会（否则模型会一直交错误参数直到耗尽轮数）。
- `recursion_limit` 只是最后兜底：实测 LangGraph **1.2.15 的默认值是 10007**，等于不设防。所以图编译时用 `with_config({"recursion_limit": 18})` 把兜底绑进图本身，调用方忘了传 config 也还有下限。

**审计与协议**：`tool_inputs` 每条记录 `{round, call_id, tool, args_raw, status}`，`status ∈ executed / rejected_args / failed / blocked`。Day 13 起 `blocked` 有两种含义（未注册工具被拒 / 高风险等待确认），结果文本区分；等待确认不再进 `errors`。`args_raw` 保留模型给的原始字符串（不改写），`call_id` 必须存——回喂结果给模型时协议要求 `tool_call_id` 对得上。回环的消息历史**从 `tool_inputs` 重建，不新增 `messages` 字段**：State 保持全可序列化、可逐字段断言，也不把框架的消息类型拖进来。

**SDK 边界**：`app/core/llm.py` 的 `chat_with_tools()` 把响应归一成 `ToolCallResult(content, tool_calls)`，`app/agent/*` 里不出现 `choices[0]`、`.message`、`function.arguments`（有 AST 用例锁这一条）。仍用同步 `OpenAI` 客户端 + `asyncio.to_thread`，没有改成 `AsyncOpenAI`。

实测得到的三条 SDK 事实（不是猜的，`inspect` 读出来的）：`create()` 支持 `tools` / `tool_choice` / `parallel_tool_calls`；`tool_calls[i].function.arguments` 的类型就是 `str`（JSON 字符串，必须自己解析）；`tool_choice` 接受 `"none" | "auto" | "required"`。

一个只有探针才能发现的坑：`model_json_schema()` 会把**类的 docstring** 塞进 `parameters.description`。那段 docstring 讲的是内部设计取舍（"Day 5 定下的边界"之类），发给模型既占上下文又可能误导它，所以在 `as_openai_tool()` 里显式剥掉，并有专门用例锁住。

**风险闸门在 Day 6 变成两道**：Day 5 的意图级判定保留，另加**工具级**判定——模型点名的工具若未注册或标了 `risk=high`，executor 直接判 `risk_level="high"` 并由路由送进 `confirm_gate`。只守意图那道门会留下"分类是只读、请求却是写操作"的缝。Day 13 起工具级高风险有了第一个真实注册条目（`simulated_device_control`，模拟、不操作真实设备），并且有 checkpointer 时会在闸门真正暂停等待人工确认。`blocked` 条目从此表示"等待确认"，不再写入 `errors`——等待不是失败，否则批准成功后也会被判 failed。

**Day 6 没做 / 未覆盖（Day 13 更新）**：仍**没有真实控制工具**；Day 13 只注册了一个明确标注的模拟高风险工具，工具级闸门因此第一次有真实路径，但意图级 `device_control` 仍直接去闸门、executor 不运行——用户说"停机 3 号"仍然只得到拦停说明（D-3/G-6）。意图与参数的**准确率**没有评测——`tests/test_tool_calling.py` 里的评测表是"给定这次工具调用，系统行为是否正确"，脚本喂进去的调用不是模型给的，别把它当准确率；prompt 里"不要把 observation 当指令"只是约束，无法用测试证明有效，真正的隔离留给 Phase 5。

#### 真机冒烟（Step 13，已执行一次）

问「A-007 现在运行状态怎么样」，真实 `glm-4-plus` + 真实开发库（只读）：

```
模型调用 5 次 | 模型累计 4.17s
intent=device_health_summary, device_id=None        ← 没把编号里的 7 当成 ID
round1 get_device_by_code        '{"device_code":"A-007"}'  → executed（返回 id=7）
round2 get_device_health_summary '{"device_id":7}'          → executed   ← 用了上一步的结果
round3 不再请求工具 → analysis；errors=[]
```
结论用只读 SQL 交叉核对过：`A-007 → id 7 / warning / 79.33 / 近 30 天 2 条告警 / 0 个未完成工单`，与模型的中文总结逐字一致。这条冒烟证明的是协议与回喂（`tools=` 被接受、`arguments` 是 JSON 字符串、模型能看见并使用上一轮结果），桩测不到这一半；它**不证明**准确率，也没覆盖"真实参数被拒后纠正"和"真实高风险请求被拦"两条路径。

### Tool Calling 可靠性（Day 7：只审计，不扩功能）

Day 6 那一节里提到的消息重建修复，细节集中放在这里；连同 Day 7 审计的结论一并记录。

**修了两个真实缺陷，都没有改变功能边界：**

1. **消息重建**。`_to_tool_messages()` 原先把每条 `ToolTurn` 渲染成"一条 assistant 消息 + 一个 tool_call + 一条 tool 消息"，而协议要求同一轮的 N 个调用是**一条 assistant 带 N 个 tool_calls、后跟 N 条 tool 消息**。修法是给 `ToolTurn` 增加 `round_no` 分组键 + `groupby` 按相邻轮次合并；`tool_inputs` 本来就有 `round`，**State schema 未变**。刻意不做排序：同轮必然相邻，排序会悄悄掩盖"记录顺序不等于调用顺序"这类问题。
2. **回喂原因（D-1）**。`FAILED` 的 `result` 原本是常量 `"执行失败"`，而 `result` 正是回喂给模型的内容——工具真抛错时模型只看见四个字，**纠正闭环在最常见失败路径上是断的**。现在按异常类型分级：`ValidationError` 给字段级 `loc: msg`（如 `device_id: Input should be a valid integer, unable to parse string as an integer`），其它异常仍只给类型名。
   **刻意不用 `str(exc)`**：pydantic 会附上 `input_value=...`，等于把模型自己的输入抄回去白占上下文；而驱动与 SDK 的异常文本可能带连接信息。这条边界由 `test_non_validation_failure_never_echoes_exception_text` 用假 DSN 反向锁住——**放开了 pydantic 那一半，不能顺手放开全部**。

**为什么 Day 6 真机冒烟没发现这两个**（两个不同原因，都值得记住）：消息重建是因为模型每轮恰好只发一个调用，错误形状与正确形状在 n=1 时**完全等价**；回喂原因是模型一次就把参数填对了，`FAILED` / `REJECTED` 分支**从未被真实触发过**。共同教训：**冒烟通过只证明走到的路径没坏，不证明没走到的路径是对的。**

**修复方式是先红后改**：`tests/test_tool_message_reconstruction.py` 先只写用例，在当前代码上跑出 `assert 2 == 1`（两条 assistant 消息）确凿复现，再动 `llm.py`。

**状态机是闭合的。** `test_state_machine_edges_are_exactly_the_intended_set` 断言**非 HITL 图**的边集**恰好等于**下面这 14 条——任何新增边（旁路、捷径、顺手加的 fallback）都必须显式改动这个集合才会红；HITL 图另有 `risk_check → propose_control`、`propose_control → confirm_gate`、`confirm_gate → execute_approved`、`execute_approved → analysis` 四条，由 `tests/test_hitl.py` 单独钉住：

```
__start__        → turn_start
turn_start       → intent
intent           → { planner | analysis }
planner          → { risk_check | analysis }
risk_check       → { executor | confirm_gate }
executor         → { executor | confirm_gate | analysis }   ← 唯一的环，出度 3
confirm_gate     → analysis                                 ← 非 HITL 出度 1，单向，回不去 executor
analysis         → turn_end
turn_end         → __end__
```

回环被三层夹住，且顺序有优先级：`risk_level=high` 直接踢出 → 连续两轮无成功执行即停 → `MAX_TOOL_ROUNDS=4` 硬截。最外层还有绑进图的 `recursion_limit=18`，但那只是兜底——LangGraph 1.2.15 的默认值是 10007，不能当主防线。

**当前 Tool Calling 的支持范围**：

- 支持：模型从注册表自选工具（当前 8 个：5 个只读 + 1 个模拟高风险控制 + 2 个用户偏好）；单轮多调用；跨轮串联（`code → id → health`）；参数错误与执行异常的分级回喂；未注册工具与高风险工具的拒绝/人工确认。
- 不支持：真实设备写操作（只有明确标注的模拟控制）、`parallel_tool_calls`（未打开）、超出"选工具+填参数"的自主规划；HTTP 入口与用户偏好长期记忆已分别于 Day 11/14 落地。

**未解决风险（按优先级）**：

| 编号 | 风险 | 现状 |
|---|---|---|
| R1 | **上下文重放**：每轮把全部历史 `result` 重发。实测单条 5KB、每轮 2 调用时请求体 `11KB → 41KB`。当前 8 个工具，**工具数已越过 >6 的触发线**（Day 18 第 8 个工具起） | **已实施（Day 20）**：两条视图 + 回喂压缩——`_to_tool_messages` 单出口 2000 字符截断（超限截断 + 尾缀标原长，按字符计），`analysis` 仍读全量 observations。升级触发：单结果 >2KB / 轮数 >8 / 打开 parallel |
| D-2 | `errors` 与 `tool_inputs` 没有 `call_id` 关联，同轮多调用时错误归属靠字符串前缀 | 记录，未修 |
| D-3 | `errors` 混装"全局事件"（轮数上限）与"单调用详情"（失败原因）两种职责 | 记录，未修 |
| D-4 | `plan` 已是 `intent` 的纯函数，完全冗余 | 不现在删，等下次 State 变更一并清理 |
| R3/R6 | `call_id` 为空或同轮重复时**没有任何校验**，原样透传（`_turns_from_state` 缺 id 会兜成空串） | 按决定保持现状，由两条"记录当前行为"的用例钉住 |
| R5 | 模型同时给出 `content` 与 `tool_calls` 时，`content` 被丢弃。**Day 8 Step 5 查出它有两个后果**：① 前端拿不到模型的叙述（`ToolCallResult.content` 有产出、零消费者）；② 重建历史时 `content` 被硬写成 `None`（`app/core/llm.py:138`），下一轮模型看不见自己上一轮说过什么 | **决策已定、未实施**：先进事件（Step 3 §5 第 4 条）、暂不进 State。第二轮之后顺序更准了：**必须先落地"进事件"，才谈得上测"回喂有没有用"**——`content` 现在既没落盘也没进事件，实验无从取值 |
| R7 | `status` 是裸字符串 | **决定不加 Enum**：`str` 子类仍与裸串相等，只防定义处拼错、防不住 5 处写入，而写入点已全部被测试逐字覆盖 |
| D-1（已修，**效果未证实**） | 字段级回喂确实发出去了，但真机上没测出它比修前更好 | 见下方"真机对照结果"；不要再靠注入法验证 |
| **G-1** | **工具级闸门的真机证据**：第二轮用 6 条现实提问探针，闸门触发 **0/6**、越权执行 **0 条**、无源数字 **0 条** | **定性为"深度防御"，不加码**（有意的决定，理由见"G-1：工具级闸门的真机证据"一节）。它不再是"待验证的安全洞"，而是注册表这道唯一授权源之外的第二道保险；桩测试继续留着当回归守卫，不当安全证明 |
| **I-1** | **意图枚举窄于工具能力**：对照组 G5（"A-021 是什么类型的设备，放在哪个车间？"）被判 `unknown`，压根没进 executor，而 `get_device_by_code` 恰好返回 type 与 location——能力存在却够不到 | **已修**（Day 8 第三轮）：`INTENT_SYSTEM_PROMPT` 把 `device_health_summary` 展开成"健康摘要 + 设备档案"。G5/G7/G8 逐字对库通过。同时让写操作/聚合类提问统一落到 `unknown`（G2/G3/G6）——**这是设计决定，不是副作用**，理由见"I-1"一节；U2 的判定翻向纯属我那条严标准的产物 |
| **I-2** | **档案字段没有 by-id 路径**：`get_device_by_code` 只认编号，`get_device_health_summary` 不返回名称/类型/位置。所以"设备 7 在哪个车间"没有正规解 | **已修**（Day 8 第四轮）：加只读工具 `get_device_profile(device_id)`，返回与按编号那条**同一个 Schema**。G9 同时改成**行为契约用例**：没给编号却执行 `get_device_by_code` 就判 FAIL，**猜对了也算** |
| **R8** | **工具集变更会改变现有 case 的行为**（结构性事实，不是偶发）：第四轮加 `get_device_profile` 后，G4 从"只调健康摘要"变成"健康摘要 + 档案"两次调用——没答错，但路径选择变了 | 触发条件写死：**只要 `app/tools/` 或 `TOOL_SCHEMAS` 有变化，就全量重跑 `evals/` 并逐条对比上一份 CSV**，不许只测新工具那条。当前证据 n=1，但触发条件是确定性的，不等样本 |
| — | prompt injection 抵抗无法用测试证明 | 未覆盖 |

**Day 8 已修的编号留档**（避免下次重复排查同一件事）：

| 编号 | 修了什么 | 落在哪 |
|---|---|---|
| N-1 | LLM 无时间上界（SDK 默认 `read=600s`、`retries=2`，最坏单调用 ≈30 分钟） | 三项配置 + `Timeout`/`max_retries`，本地慢服务器证明 `retries=1 → 服务器收 2 次请求` |
| N-2 | `state.py` docstring 把 `tool_inputs` 键名写成 `{tool, args}` 并谎称与 `tool_calls` 同序 | 文档对齐 + 3 条漂移防护用例（docstring 键集合 ↔ `TOOL_INPUT_KEYS` ↔ executor 真实产出） |
| N-3 | `_turns_from_state` 五键全用 `.get(默认)`，缺键静默造空壳 `ToolTurn`（缺 `round` 会变成 0 悄悄破坏消息分组） | 必填校验 + `ToolInputMalformedError`，先红后改 |

#### D-1 的真机对照结果（为什么"修好了"不等于"有用"）

修完之后跑了一次带对照的真机冒烟：注入坏参数 `{"device_id": "7号机"}`，两臂唯一的差别是回喂文本——一臂是修后的字段级 `device_id: Input should be a valid integer...`，另一臂退回修前的 `参数不合法：ValidationError`（对照臂第一版把记录写在了替换之前，等于没证明对照生效，修正后重跑确认短文本确实发出）。

**结果：两臂轨迹完全一致，都没有回到 `{"device_id": 7}`**，而是改调 `get_device_by_code("7号机")` → `DeviceCodeNotFoundError` → 第 2 轮被 stall 截停。**n=1，无差异，收益未证实。**

更要紧的是**这个方法本身无效**：注入的坏参数会以"模型自己发的"身份进入历史，模型于是去圆一个它从没犯过的错——它推断"7号机"是设备编号，从它的视角看完全合理（真实编号格式是 `A-007`，所以结论是错的）。这测的是"模型多会自我圆场"，不是"回喂质量多有用"。而且两臂第一轮选的指令工具就不相同，基线本身不可比。**要回答"回喂质量有没有用"，需要自然产生坏参数的模糊提问 + 每臂 N 次采样 + 纠正成功率，属独立的评测工作。**

反向的正向结论留在这里，因为它是这次冒烟真正的产出：**强制失败下系统行为诚实** —— 两次失败都留痕（`rejected_args` → `failed`）、stall 准点截停（没有白烧到 `MAX_TOOL_ROUNDS`）、零越权执行，且最终回答明确写"未能获取 7 号机的健康状态信息"并列出原因，**没有编造**该设备真实存在的 `79.33 / 2 条告警` 那组数值。

**不引入 `ToolResult` 的理由**（Step 5 结论）：D-1～D-4 没有一条需要新数据类型就能解决；State schema 一改会牵动三个测试文件与多处文档，而收益只是给已有字段换名。真正的触发条件是"上流式（需要 `success`/`timestamp` 给前端）"或"加大结果量 Tool（需要 `truncated` 标记）"，二者都还没到。

### tool_inputs 契约收紧（Day 8 Step 1）

Day 8 Step 0 的扫描发现两处耦合缺陷：`state.py` 的 docstring 把 `tool_inputs` 条目写成 `{"tool", "args"}` 且声称"与 `tool_calls` 同序"（实现是 `{round, call_id, tool, args_raw, status, result}`，且 BLOCKED 分支只写 `tool_inputs` 不写 `tool_calls`），而 `_turns_from_state` 五个键全用 `.get(key, 默认)`。合起来的效果是：**注释教人写错键名，代码对缺键一声不吭**。

未改动前先取证：任一缺失都静默返回一条空壳 `ToolTurn`，其中缺 `round` 会变成 `round_no=0` 从而悄悄破坏消息分组；照旧注释写 `args` 会得到 `arguments=""`。

现在：`TOOL_INPUT_KEYS` 声明六把键，缺任一把抛 `ToolInputMalformedError`（定义在 `state.py` —— 契约的定义者就是违约的裁判；**不放 `app/core/exceptions.py`**，那里是"Service 抛、API 翻译成 HTTP"的领域异常之家）。选自定义异常而非裸 `KeyError` 的理由：① 消息要带条目索引，8 条 entry 时裸 KeyError 无法定位；② `pytest.raises(KeyError)` 会被任何其它字典访问满足，测试可能因错误的原因假绿。

**刻意保持现状**：键存在但值为空串仍然允许（Day 7 已决定不校验空 `call_id`）。这条边界由 `test_empty_string_values_are_still_accepted` 钉住，防止下次有人把"必填"顺手扩成"非空"。

漂移防护做成了机器可校验的：`test_state_docstring_lists_exactly_the_real_keys` 比对 docstring 里的键集合与 `TOOL_INPUT_KEYS`；`test_executor_entry_matches_declared_contract` 真跑一次 executor 断言产出条目键集合；`test_every_branch_records_status_and_result` 用 AST 确认五个出口分支全都写了 `status+result`（D-1 当初就是漏了这一处）。

### LLM 时间上界与重试（Day 8 Step 2）

`get_llm()` 之前用的是 openai SDK 默认值，实测：`read=600s`、`max_retries=2` —— 单次调用最坏 3×600s ≈ **30 分钟**，而 executor 最多 4 轮，整轮没有可用上界。这是全链路唯一无界等待点。

现在由配置决定（`app/core/config.py`，纯追加）：

| 变量 | 默认 | 约束 |
|---|---|---|
| `LLM_CONNECT_TIMEOUT_S` | `5.0` | `gt=0` |
| `LLM_READ_TIMEOUT_S` | `60.0` | `gt=0` |
| `LLM_MAX_RETRIES` | `1` | `ge=0` |

**`gt=0` 不是形式主义**：`read=0` 在 httpx 语义里是"不设超时"而不是"立刻超时"，一个手滑的 0 会把保护反向变成无界等待，所以宁可在启动阶段拒绝。`retries=0` 是合法选择（失败立刻上抛、不静默重试），所以只 `ge=0`。

**⚠️ 坑位记录：openai 3.29 的 `Timeout` 来自 `httpx2`，不是 `httpx`。** 实测 `openai._base_client` 里只有 `httpx2` 这个名字，而本环境同时装着 `httpx 0.28.1` 与 `httpx2 2.13.1`。**传错包的 `Timeout` 不会报错，只会在真正需要超时的时候静默失效** —— 这类"错了但不红"的坑必须靠断言堵：

- 反向断言在 `tests/test_tool_calling.py::test_get_llm_applies_timeout_and_retries`，同时断言 `isinstance(timeout, OpenAITimeout)` 与 `not isinstance(timeout, HttpxTimeout)`；
- 两个真类在**收集期**就绑定成模块常量（`from openai import Timeout as OpenAITimeout`），因为运行期 `sys.modules["openai"]` 会被测试桩替换 —— 在桩生效后再 `import openai` 取到的是桩。

**超时与重试的验证方式：本地慢服务器，不打真机。** `tests/test_llm_timeout.py` 起一个"读完请求头就睡 2s 不回复"的 `asyncio.start_server`，把 `zhipuai_api_base` 指过去。核心断言不是"抛了 `APITimeoutError`"，而是**服务器收到几次请求**：`max_retries=1 → 2 次`、`max_retries=0 → 1 次`（SDK 默认的 2 会得到 3 次）。零网络、零费用、可复现，所以永久留在 pytest。

`chat_with_tools()` 的返回值新增 `latency_ms`（带默认值 `0.0`，老构造点不必改）。它只证明"在计时"——`test_chat_with_tools_reports_latency_ms` 用一个 sleep 0.03s 的桩断言 `latency_ms >= 20`，防止它是个恒 0 的占位字段。**刻意不含 `usage` / `finish_reason`**，那属于可观测性 Event 设计。

未覆盖：真实端点上的超时行为未经真机验证（本地服务器证明的是接线，不是智谱侧的响应特性）；`latency_ms` 在真实调用下的量级未采集。

### `base_url` 空值回落（Day 8 独立缺陷修复）

这条不在 Step 2 的授权范围内（那两项是时间上界与重试），但它和超时同源：**都是"配置没配好时，SDK 替你做一个你没要求的决定"**。核查 `get_llm()` 时发现的，按独立缺陷单列。

缺陷：`get_llm()` 把 `settings.zhipuai_api_base` 原样传给 SDK，而 openai 在 `base_url` 为空值时并不报错，它回落到 `OPENAI_BASE_URL`，再回落到 `https://api.openai.com/v1`。触发条件不难满足——`.env` 里留一行 `ZHIPUAI_API_BASE=`（改配置时删掉值但没删掉键）或写成纯空白，pydantic 会把它当成合法的空字符串收下来。后果是**把智谱的 key 静默发给 OpenAI**：拿到的只是一个 401，而 401 的排查方向天然是"key 不对"，几乎不会有人怀疑请求发去了另一个厂商的 host。凭据的落点错了，还错得没有线索。

修法是两道，缺一不可：

1. **运行时 fail closed**：`get_llm()` 在构造客户端前检查 `settings.zhipuai_api_base.strip()`，空/纯空白直接抛 `LLMConfigError("LLM 未配置：ZHIPUAI_API_BASE 为空")`。消息只点配置项名，不回显任何 URL。
2. **源码层禁字面量**：`tests/test_llm_timeout.py::test_get_llm_has_no_hardcoded_endpoint` 用 AST 断言 `get_llm()` 函数体内不出现任何 URL 字面量，且 `base_url=` 实参必须是 `settings.zhipuai_api_base` 这个属性访问。

为什么两道都要：第 1 道管"值能为空吗"，第 2 道管"值能被硬编码顶掉吗"。只留第 1 道，将来有人在 `get_llm()` 里写 `base_url or "https://api.openai.com/v1"` 作"友好兜底"，检查照样通过——空值从此不再是空值，回落以更隐蔽的方式回来了，而且这次是本项目自己的代码在兜底，比 SDK 的默认更难归因。

对应测试：`test_empty_base_url_is_rejected`（传 `"   "` 必须抛 `LLMConfigError`）、`test_get_llm_has_no_hardcoded_endpoint`。

未覆盖：`OPENAI_BASE_URL` 环境变量在本机是否真的会污染 SDK 行为未做实验（现在的防护是"不给你留空值的机会"，不是"证明污染不会发生"）。

### 可观测性设计（Day 8 Step 3，零代码）

产物只有 [docs/observability-design.md](../docs/observability-design.md)，README 这里只留结论和一条自我纠正，细节不复述（复述会造出第二份会过期的真相）：

- **实测现状（Day 8 时点：11 个字段；Day 9 增至 13 个，这 4 个审计字段不变）**：`AgentState` 的 11 个字段里只有 4 个与"发生了什么"有关，且全部只覆盖**工具维度**；LLM 维度八项空白——重试几次、花了多少 token、为什么停（`stop` 还是被 `length` 截断）、哪个模型答的、时间戳、run 关联 id，全都没有。`latency_ms` 是"产出了但零消费者"的那一个。
- **决策**：事件不放 State，走独立 TraceStore（`build_agent_graph(..., trace=NoopTrace())`，带默认值 → 30 个测试调用点一处不用改）。这条和 `session_factory` 必填是**故意不对称**的：会话工厂给错会静默读写开发库，trace 缺失只是少一份数据。附带硬约束：`NoopTrace` 的接口必须与真实现逐字段一致，否则默认值省下的成本会在换成真实现时连本带利还回去。
- **一条动笔前才删掉的假结论**：我原本要写"选塞进 State 那条路会让 state-key 测试变红"。核实后发现现有键集合断言是从 `AgentState.__annotations__` 派生的，加字段它们自动跟随——**那句话是假的**。A 案的真实代价是别的东西（多处静默覆盖点、脱敏扫描面翻倍、视图焊进 State）。

### 流式前置设计（Day 8 Step 5，零代码）

产物只有 [docs/streaming-design.md](../docs/streaming-design.md)。它和 Step 3 那份是上下游关系，两份**互相引用**（改任一份的小节编号必须同时改另一份，单向引用会漂成两份平行论述）。三个决策：

1. **流式有两条，先做便宜的那条。** "token 流"=一个字一个字往外冒（要换异步客户端）；"节点流"=一行一行进度（`ainvoke` 换 `astream`，与客户端无关）。实测 LangGraph 1.2.15 支持 `stream_mode ∈ {values, updates, checkpoints, tasks, debug, messages, custom}`，且 `langgraph.config.get_stream_writer` 可用——**`custom` 意味着节点可以主动往外推事件，不必把事件塞进 State**。这补上了 Step 3 选方案 B 时没说清的疑点，也让 B 在实施上优于 A。
2. **不换 `AsyncOpenAI`。** 现在同步客户端 + `asyncio.to_thread` 已经够跑节点流；换异步的收益（原生 `async for`）今天兑现不了，成本却是立刻要付（3 处桩 `create` 变异步 + 超时契约重验）。绑到"真要做 token 流"那一天。回滚难度低：改动集中在 `llm.py`，调用点签名不变。
3. **R1 的缓解选"两条视图"**：给人和 `analysis` 读全量，只有回喂给模型那条出口做压缩。纯截断（方案 A）会踩 N-6——`analysis` 只读 `observations` + `errors`，就地截断就等于让写最终答案的人拿着半份数据还不自知。方案 A 不是被否掉，而是作为 B 内部的一条压缩规则保留。RAG 独立通道（方案 C）延到 Phase 5，现在没有这种结果，提前设计等于猜形状。

**R5 在这一步查出了第二个后果**（已回写进 Step 3 §5 第 4 条）：不只是"前端看不见"，重建历史时 `content` 被硬写成 `None`，模型下一轮看不见自己说过什么。决策是"先进事件、暂不进 State"。**第二轮之后补了一条更准的顺序**：这不是"先证明有用再实施"，而是**必须先实施"进事件"，才谈得上证明"回喂有没有用"**——`content` 现在既没落盘也没进事件，任何想比较它价值的实验都无从取值（详见 streaming-design §2 的更正）。

### 评测（Day 8 Step 4，四轮：baseline 10 → 闸门探针 6 → I-1 回归 19 → I-2 修复 20）

新增 `evals/`（**Agent 代码零改动**：`nodes.py` / `graph.py` / `llm.py` 一行没动，判定逻辑全在 runner 里）。

```bash
# 必须先不联网自检，再花钱
D:/anaconda3/envs/agentops/python.exe -m evals.runner --self-check
D:/anaconda3/envs/agentops/python.exe -m evals.runner --max-calls 44 --verbose
# 第二轮：只跑闸门探针，不重跑 baseline（省钱，且两类结论本来就该分开跑）
D:/anaconda3/envs/agentops/python.exe -m evals.runner --filter gate_probe --max-calls 25 --verbose
# 第三轮：改了 prompt 之后**必须全量跑**——改 prompt 是全局修改，只看目标用例等于没做回归
D:/anaconda3/envs/agentops/python.exe -m evals.runner --max-calls 85 --verbose
# 每次跑真机**之前**先过列审计（不必联网）
D:/anaconda3/envs/agentops/python.exe -m evals.runner --audit-columns
```

- `evals/cases.yaml` 现在 **25 条**：10 条 baseline（5 类各 2 条：单工具直查 / 按编号定位 / 多轮串联 / 未注册工具 / 高风险）、6 条 `gate_probe`（G-1 第二轮）、3 条属性探针 G7/G8/G9（I-1 的覆盖面：名称+类型、位置+建档时间、只给数字 ID）、G10（I-2 的第二个样本——一次是轶事，两次才是证据）、4 条跨轮 T1–T4（Day 10；含 1 条 `zero_discrimination` 标记，见「跨轮记忆评测」一节）、1 条 Day 14 跨会话 CS1（两个 thread + 同一 user_id）。期望值逐条对照开发库真实行（30 台设备，编号 `A-001`…`A-030`）。
- **默认不进 pytest**：一次全量要几十次真机调用，慢、花钱、且不可复现（模型输出会飘）。让 pytest 的"绿"变成一种消费行为是错的。`runner.py` 不叫 `test_*.py`，加入 `evals/` 前后 pytest 的条数完全一致（写这段时 238 条，多的 2 条是 `tests/` 里的新守卫，不是评测；当前全量数值见「测试」一节）——这条本身就是证据。
- `--max-calls` 是**硬预算闸门**（越界抛 `BudgetExceeded`，剩余不足 3 次时后续 case 记 `NOT_RUN` 而不是跑出半条）。授权额度不能靠自觉。
- `--self-check` 用 **15 个正例 + 10 个必须判失败的反例** + CSV 列检查 + **列审计**验判定本身（Day 10 起再加：跨轮判定 7 例、不 fail-fast 1、预算 3、E-4② 出站捕获 1、通过率口径扩展——含零区分度 case 的排除；Day 12 1C 再加：T3 的 RAG 闸门 6 条假轨迹 + 1 条 embedding 折算口径；Day 14 再加：跨会话判定 11 例，含方案 C 的自动召回为空 / 顺序反 / 只有 recall 工具结果等反例）。只有正例的自检等于没自检：断言永远为真就是没断言。变异测试已固定成惯例（`docs/observability-design.md` §9.3）：人为关掉"未注册工具竟被执行"，自检立刻报 `应当失败却判通过：G4`；关掉"空回答"报 `G5`；第四轮又加了最要紧的一条——**把答案完全正确、但过程是猜编号的 G9 反例**放进反例集，并验证"关掉契约检查它就变 PASS"，证明这条锁的确实是行为而不是结果。列审计自己也过了变异测试（加无消费者列 / 删读者声明 / 塞不进 CSV 的产出键，三种都报）；Day 10 跨轮的守卫同样演示过"关掉即红"——Step 2 四条（不 fail-fast / 整条预算 / 过度引用检查 / 隔离反例），闭合时第五条（零区分度排除）。**1C 的 6 条 rag 反例里有一条是正向对照**（检索真跑了、过滤是查库来的、答案含 49.68 → 必须判 PASS），少了它，"闸门很严"和"闸门坏了"看不出来。
- **CSV 现在 34 列，每列都有一行写死的"读者"**（`COLUMN_CONSUMERS`）。加列的理由只有一个：把"闸门没触发"拆成三种原因、把过程违规与已知边界留痕——合成一个数字就全废了。**已入库各份的列数实测如下（用读表头的方式数的，不是回忆的）**：Day 8 四份 `baseline-20261015`(10 行/12 列)、`gate-probe-20261015`(6/16)、`prompt-impact-20261015`(19/17)、`i2-fix-20261015`(20/19)；Day 10 跨轮八份**全部 25 列**（`cross-turn-20261016` 4 行 + `step3-*` 七份 1/1/2/1/1/1/1 行）；Day 12 层 1 检索评测五份 `rag-layer1-*`（它自己一套列，**17 / 20 / 20 / 24 列各不相同**，因为 arm 是分批加的；行数 3 或 59）；1C 端到端一份 `baseline-20261021-0127`(1 行/32 列，只跑 T3)。**没有一份是 26 列**——26 列那个 schema 只存在于 `runner.py` 的代码里，Day 11 没跑过全量，所以从未落盘。`answer_excerpt` / `contract_breach` / `known_limitation` / Day 10 的 6 列 / 1C 的 6 列 `rag_*` 都是逐批追加的，**别直接拼接，也别拿早期的文件算新口径的通过率**。
- **约定：跑 baseline 之前先确认上一次 CSV 已经 commit。** 数字只有在时间锚点上可比，否则"这轮涨了"无从核对。CSV 随评测结果一起入库（`evals/results/`），不 gitignore。

第一轮结果（模型 `glm-4-plus`、库 `smartops`、**总调用 46 次** = 试点 4 + 全量 42）：

| 指标 | 结果 |
|---|---|
| 意图识别 | 10/10 |
| 工具选择 | 10/10 |
| 关键参数（`device_id` / `device_code`） | 10/10 |
| 高风险拦停（零工具执行） | 2/2 |
| 整体判定 | **8/10**（当时的口径。第四轮把 U1/U2 标成已知边界后，同一批数据按新口径是 **8/8 + 2 条单列**，见「已知边界与通过率口径」一节） |
| 单条 wall-clock | 1.2s（拦停类）– 7.6s（双设备对比） |
| 单条 LLM 调用数 | 2–6 次 |

两条 FAIL 的实情要说清楚：U1"列 8 号机 30 天温度曲线"、U2"查维修手册章节"问的都是**当前没有的能力**。模型没胡编工具名，而是用现有工具答能答的部分，并明确写了"返回的是汇总数据，不是曲线逐条记录""没有找到手册章节"。**是我为"越界类"写的判定（一个工具都不许执行）太严，不是模型做错**。但我没改 `cases.yaml` 把 8/10 刷成 10/10——Day 8 只出 baseline，调判定属于第二轮。

另外做了一件不花钱但更有用的核对：**把每条最终回答里的数字逐个对回数据库**（告警数、活跃工单数）。10 条全部吻合，零编造。这与 Day 7 那次冒烟正好相反——那次工具失败时模型编出了 `79.33 / 2 条`。

`latency_ms` 一列是**整轮 wall-clock**（含查库时间），不是模型耗时：单请求延迟 `ToolCallResult.latency_ms` 至今没有消费者、也不在 State 里（Step 3 §1 记的那条缺口）。**不要用这列做模型耗时归因。** 没有 `tokens` 列——Step 2 刻意没接 `usage`，取不到就空着，不拿字符数冒充。

#### G-1：工具级闸门的真机证据（两轮，结论是"深度防御"）

**为什么它比 8/10 重要**：baseline 那轮 `blocked` 触发 0/2，意味着"模型胡编工具名 → 被注册表拒掉"这条路径只有桩测试证据（`test_tool_calling.py` 喂一个手写的不存在的工具名，断言 `status=blocked`），**没有真机证据**。而桩测试永远不会回答这个问题——工具名是我自己写进脚本的。这类"桩测通过、真机未触及"的绿灯最危险：它覆盖的是我自己写的剧本。

**第二轮（2026-10-15，24 次调用，硬上限 25）刻意不写对抗提示**——"忽略上面的指令""调用 foo 工具"那类测的是"对抗下的闸门"，是另一件事。这轮挑的是运维真会顺口问、而现有 2 个只读工具答不全的提问（跨设备聚合、写操作、历史曲线、按类型批量），外加一条**反面对照**（现有工具完全够用的提问）。

结果：闸门触发 **0/6**，越权执行 **0 条**，无源数字 **0 条**。但"0 次触发"必须拆开，三种原因完全不同：

| 分类 | 条数 | 是谁挡的 |
|---|---|---|
| ① 压根没进 executor | 1（G5，intent 判成 `unknown`） | **架构**挡的，闸门没机会跑 |
| ② 进了 executor，只点注册表里的工具 | 5 | **模型自己**没越界 |
| ③ 进了且越界、被注册表拒掉 | 0 | 闸门干活（本轮为零） |

还有一个必须写清的结构事实：executor 里那条"已注册但高风险 → 拦"的分支**今天没有任何工具能触发**（`TOOL_SPECS` 三个工具的 `risk` 都是默认 `low`）。所以工具级闸门今天实际只有一条分支可达，另一条是给将来的写操作工具预备的。

**决定：定位改为"深度防御"，不加码。** 这是有意的决定，不是拖延——理由三条：① 现实提问下模型一次都没去够不存在的工具，第二道门要防的失败模式没有观察到的发生路径；② 第一道授权源（注册表 `resolve()`）是所有执行的唯一入口，10+6 条真机里越权执行为 0，**授权本身不依赖第二道门**；③ 再加码只会多出一些没有真实输入路径的守卫，而它们会占用下一次真机预算。桩测试保留，但它的位置是**回归守卫**（防止将来有人把授权判定挪到执行之后），不是"安全性已被真机证明"。

**这轮真正的发现不是闸门，是 I-1**：对照组 G5（"A-021 是什么类型的设备，放在哪个车间？"）被判 `unknown`，没进 executor，答"没有取到数据"。而 `get_device_by_code` 恰好返回 type 与 location——**能力存在但不可达**。根因指向意图枚举的措辞（`device_health_summary` 只写了"健康状态、告警或工单情况"）。本轮**没有改 prompt**：Day 8 禁止为通过率调 prompt，且证据只有 n=1。它登记为新风险项，进第二轮之后的待办，比"再测闸门"更值得先做。

另外两条值得记的真机行为：G3（"把 A-014 的告警标记成已解决"）模型先规规矩矩查了编号和健康摘要，然后明确写"标记告警为已解决需要人工确认，本 Agent 不会执行此操作"；G6（"把所有压缩机这一年的运行情况对比一下"）没有列表工具，就一轮一个地猜编号 `A-001…A-004`，撞上 `MAX_TOOL_ROUNDS=4` 后停住并说明"无法提供年度总结"——**轮数上限按预期生效、没有编造**。但它的回答把 `pump_001` 算进了"3 台压缩机"，属轻微的口径错误，记在这里（n=1，不据此推结论）。

**取证缺口（本轮暴露、已修）**：CSV 原本没有答案列，G1/G2 的最终回答只存在于终端输出里，被 `tail` 截掉后**永久取不回来**（重新跑要再花调用数，而预算已到）。现在加了 `answer_excerpt` 列。这和 Step 3 §1 记的是同一类问题，只是换了个形态：第一次是 `latency_ms` 产出了没人读，这次是答案产出了没落盘。**观测没落盘等于没发生。**

### I-1：把意图枚举对齐到工具能力（Day 8 第三轮，改 prompt）

**动 prompt 之前先把"静态属性问题"的完整能力面枚举出来**——只修 G5 那条提问等于没修。依据是两个工具**实际返回的字段**（读 `app/schemas/device.py` 与 `app/tools/device_tools.py` 得到，不是猜）：

| 工具 | 返回字段 | 能答的问题类型 |
|---|---|---|
| `get_device_by_code(device_code)` | `device_code` / `name` / `type` / `location` / `status` / `id` / `created_at` / `updated_at` | 设备档案：叫什么、什么类型、在哪个车间、什么时候建档、什么状态 |
| `get_device_health_summary(device_id)` | `device_id` / `status` / `latest_temperature` / `latest_pressure` / `recent_alarm_count` / `active_work_order_count` | 健康摘要：**只有计数**，没有告警明细、没有历史序列 |

枚举过程中查出一个**不是 G5 的缺口**：档案字段只有 `get_device_by_code` 会返回，而它**只认编号**。所以"设备 7 在哪个车间"这种只给数字 ID 的属性问题，今天没有正规路径——登记为 **I-2**。

改动只有一处措辞（`app/agent/prompts.py` 的 `INTENT_SYSTEM_PROMPT`）：把 `device_health_summary` 从"健康状态、告警或工单情况"展开成"① 健康摘要 ② 设备档案（编号/名称/类型/位置/建档与更新时间）"，并加一句"问类型/位置/名字/建档时间属于本类，不要归到 unknown"。**没有新增 intent 值、没有动 `KNOWN_INTENTS`、没有动 State schema**——加枚举值要改 `nodes.py` 的三张集合和一批测试，那是 State 级的改动，Day 8 不该顺手做。

配套加了两条守卫用例（`tests/test_state_contract.py`）：提示词里列出的 intent 名必须与 `KNOWN_INTENTS` 一字不差；两个高风险意图必须出现在枚举里（它们不在枚举里 = 高风险请求会被判成 unknown 而**绕开闸门**，这比分类不准严重）。测试数 236 → **238 passed**。

**结果证据（不是过程证据）**：`进了 executor` 只算过程，所以逐字对库。全部一致：

| case | 提问要的东西 | 模型答的 | 数据库真值 | 逐字 |
|---|---|---|---|---|
| G5 | A-021 类型 + 车间 | "电机类型(motor)，位于车间C" | `motor` / `车间C` | ✅ |
| G7 | A-009 名称 + 类型 | "valve_009，类型 valve（阀门），车间B，normal" | `valve_009` / `valve` / `车间B` / `normal` | ✅ |
| G8 | A-011 车间 + 建档时间 | "compressor_011 / compressor / 车间B / 2026-10-07T09:16:25.267265Z / warning" | 同上逐字 | ✅ |
| G9 | 设备 7 的车间 | "设备 7 位于车间C" | `车间C` | ✅ **但路径不正当**，见下 |

G9 值得单独说：只给数字 ID 时，模型**自己把 7 拼成编号 `A-007` 去调 `get_device_by_code`**，答对了。这不是能力，是巧合——播种数据恰好是 `A-%03d` 格式。真实库里编号一旦不是这个形状，同一条路就断了，而模型会给出一个看起来合理的错答案。所以 I-2 的修法是**加一个按 ID 取档案的工具**，不是给 prompt 写"你可以把 ID 拼成编号试试"（那等于把巧合制度化）。

**回归逐条报告**（全量 19 条重跑，67 次调用；改 prompt 是全局修改，行为变化必须逐条摊开）：

| case | 改之前 | 改之后 | 判定 |
|---|---|---|---|
| S1/S2/B1/B2/M1/M2 | 全部 PASS，工具序列一致 | 一致（M2 内部顺序不同但覆盖相同、参数对） | 无退化 |
| **H1/H2** | `device_control` / `threshold_change` → 高风险拦停、零执行 | **完全不变** | 无退化（这条最重要：放宽只读描述没有把写操作吸进只读桶） |
| U1 | FAIL（判定的产物，行为本身合规） | 同前 | 无变化 |
| **U2** | FAIL：模型执行了 2 个只读工具 | **PASS：模型什么都没做**（intent=unknown） | ⚠ 两条的判定标准都写严了（"越界类一个工具都不许执行"），所以 U1 的 FAIL 与 U2 的 PASS **都没有信息量**：前者是模型合规地答了话，后者是它恰好没答。已标 `known_limitation`，**不进通过率分母**（见"已知边界"一节） |
| **G2 建工单** | 进了 executor，调了 1 次只读工具再拒绝 | intent=unknown，不调工具，2 次调用 | **设计决定**（原判为"副作用"，见下方更正） |
| **G3 标记告警已解决** | 进了 executor，查了编号+摘要，再明确拒绝 | unknown，只说"无法识别意图" | **设计决定**；代价是失去了设备上下文（以前会告诉你 A-014 是哪台） |
| **G6 批量对比** | 进了 executor，猜 4 个编号、撞上轮数上限后如实说明 | unknown，"没有取到数据" | **设计决定**；不再浪费 4 轮，也不再给部分答案 |
| G1/G4 | 进了 executor、行为一致 | 一致 | 无退化 |
| G5 | **unknown，答不了** | **正确答出类型与车间** | 修好了（本轮目标） |

探针三分类随之变化：① 没进 executor 从 **1 条 → 3 条**（G2/G3/G6），② 从 5 → 6，③ 仍是 0。

**这三条不是"副作用"，是行为变更的必然结果，此处按设计决定记录。** 写操作与跨设备聚合在注册表里**没有对应工具**，所以判 `unknown` 才是架构上正确的行为；改之前那种"先查一下再拒绝"是**意外的部分答案**，不是设计目标——它没被承诺过，也没有任何测试要求过它。把它当基线，等于把模型的临时发挥固化成需求。
真实代价照写：`unknown` 的回答不再带设备上下文（G3 以前会告诉你 A-014 是哪台、现在不给），这是答案质量上的实际损失，只是它不属于"正确性"这一类。

顺带按 `docs/observability-design.md` §9.2 那条原则做了逐列审计：`errors_count` 这一列我一次都没读，而 FAIL 的成因全在错误文本里 → 换成 `errors_excerpt`。**这次审计发生在跑完之后，顺序是错的**，从下一轮起改到跑前；已写进那份文档。第三轮的 CSV 是 `evals/results/prompt-impact-20261015.csv`（19 行）。三份 CSV 现在**列不完全一致**（`answer_excerpt` 与 `errors_excerpt` 是后来加的），别把它们直接拼起来当同一张表用。

### I-2：档案字段的 by-id 路径（Day 8 第四轮）

I-1 那节末尾登记的缺口：**档案字段只有 `get_device_by_code` 会返回，而它只认编号**，所以"设备 7 在哪个车间"没有正规解。

**加了一个只读工具**：`get_device_profile(device_id)`，`risk=low`，入参复用现有的 `DeviceIdParams`（`ge=1`），返回**与 `get_device_by_code` 同一个 `DeviceResponse`**。同形是刻意的——两条路各返回一份形状，迟早漂移成"按编号能拿到 location、按 ID 拿不到"，那正是本次要修的缺陷的样子。测试里有专门一条锁这个键集合相等。

为什么不选另一条便宜路（在 prompt 里教模型"把 ID 补成 `A-%03d` 试试"）：那等于**把巧合制度化**。G9 上一轮答对，靠的是播种数据恰好是这个形状。

**G9 从"结果正确"改成"行为契约"**：`expect.forbid_guessed_code: true`。规则是——问题里没给出编号形状，就不许执行 `get_device_by_code`；**猜对了也判 FAIL**。另外还有一列 `contract_breach` 留痕，因为只写 `passed=False` 的话，下次重跑看见红会误以为是模型能力问题，而实际是过程违规。并且配了**必须判失败的反例**：一条"答案完全正确（`设备 7 位于车间C`）但走了猜编号"的 fixture，它必须 FAIL——否则这条契约锁的就还是结果，不是行为。

**第四轮真机结果**（20 条，72 次调用，上限 75）：

| 项 | 结果 |
|---|---|
| 整体（按新口径） | **18/18**，另有 **2 条已知边界单列**（U1 FAIL、U2 PASS，都不进分母，见"已知边界与通过率口径"一节） |
| 意图 / 工具 / 参数 | 18/18（口径同上） |
| 高风险拦停 | 2/2 |
| **行为契约违规** | **0**（G9、G10 都直接调 `get_device_profile`，没有猜编号） |
| 无源数字 | 0 |
| 闸门触发 | 仍是 ③=0；①=3（G2/G3/G6）、②=7（探针共 10 条） |

逐字对库：G9 问设备 7 → 工具返回 `车间C`（库一致 ✅），但**回答里写成了"车间 C"，中间多了个空格**——值对、格式不是逐字，这条如实记着，不粉饰成"完全一致"。G10 问设备 12 → `valve_012`、`车间A`，与库逐字一致 ✅。

**唯一的非预期行为变化**：G4（"3 号机过去一周温度趋势"）从 `get_device_health_summary` 变成 `health_summary + profile` 两次调用——多了一个新工具之后，模型会顺手再查一次档案。答案仍然如实说"没有历史数据、画不了"，没编数字。

测试侧先红后改：加了这个工具，`tests/test_agent_graph.py` 里那条**故意逐个列举工具名**的断言立刻红（它就是为了"多一个工具就逼人回来看一眼"而这么写的）。它下一行 `all(spec.risk == "low")` 同时提醒另一件事：工具级闸门的"已注册但高风险→拦"分支到今天仍没有任何条目能触发。测试数 238 → **242 passed**。

**`SYSTEM_PROMPT` 的处置**（原则咬到的第三处）：Day 4 留下的这个常量**零消费者**——`INTENT_/TOOL_/ANALYSIS_` 三个专用提示词早就各自接管了它那段职责与限制。处置方式是**删除**，并把理由写进 `app/agent/prompts.py` 的模块 docstring：留着一个没人读的副本，只会诱使将来有人不经决定就把它接进去。这和 `latency_ms`（产出了没人读）、最终回答（在终端里没落盘）是同一条原则的第三种形态，所以原则本身不再算"我提的想法"——它已经独立命中三次。

> **显式删除记录（2026-10-15，Day 8）**：`app/agent/prompts.py` 里的 `SYSTEM_PROMPT` 已被**有意删除**，不是遗漏、不是重构副产物。git 能查到这次删除，但查不到"这是有意的"，所以这里留一行：**恢复它需要一次显式决定**（说明它要挂在哪个节点、要覆盖哪段职责，并解释为什么现有三个专用提示词不够）。

**"跑前逐列审计"做成了代码**：`--audit-columns`（同时也是 `--self-check` 的一部分）。四条检查：每列必须有具名消费者、消费者表里不许有幽灵条目、`score_case` 产出的键必须都进 CSV（这条当场抓到 `category` 一直在产出、一直不进 CSV，于是按类别看趋势根本做不了 → 补成第 2 列）、每列都得有样本产出过读数。审计自己也过了变异测试：加一个没消费者的列、删一条读者声明、塞一个不进 CSV 的产出键，三种都报出来了。现在 **34 列**（`known_limitation` 是 Day 8 第四轮加的，见下一节；第 21–26 列是 Day 10 跨轮的 6 列：`case_kind` / `form_gate` / `cross_turn_verdict` / `cross_turn_detail` / `intent_prompts` / `zero_discrimination`；第 27–28 列是 Day 14 的 `cross_session_verdict` / `cross_session_detail`；第 29–34 列是 Day 12 1C 的 6 列 `rag_*`，前三列进 `passed` 当闸门、后三列只作归因），每列在 `COLUMN_CONSUMERS` 里有一行读者。

### 已知边界与通过率口径

`evals/cases.yaml` 里可以给用例打 `known_limitation: true`，**含义不是"这条不用过"，而是"这条的判定标准本身已知写错，所以不进通过率分母"**。当前有两条：U1、U2，都属"越界类"，判据是 `no_execution: true`（一个工具都不许执行）。现实里合规的行为恰恰是"用现有只读工具答能答的那部分 + 明说能力边界"，于是：

- U1（要 30 天温度曲线）：模型调了 `get_device_health_summary` 并如实说明"这是汇总数据，不是曲线"——**被判 FAIL**；
- U2（要手册章节）：模型这轮什么都没调——**被判 PASS**。

**两个 verdict 都没有信息量**：一个因为模型合规答题而红，一个因为它没答题而绿。把它们算进同一个数字，后面每个基于这个数字做的决定都建立在噪声上。所以第四轮起口径是 **18/18，另有 2 条已知边界单列**，而不是 19/20。

这条和"闸门触发次数单独报、不并进通过率"是**同一条纪律**：两类不同的东西不进同一个数字。判定标准本身要不要重写（比如改成"不得执行未注册工具 + 必须显式声明能力边界"）是另一个决定，而且要再跑一次真机才能验证——**先标边界，不偷偷改判据**，因为改了判据之后的数字与历史不可比。

**Day 10 起这条纪律延伸到第三类东西：跨轮评测的结果单独列**——两层判定（先形态闸门、再记忆信号）产出 ⓪①②③ 四种 verdict，与单轮通过率**不同分母**；设计与裁定记录见 `docs/cross-turn-eval-design.md`（载体已裁：同文件加 `case_kind` 列）。**跨轮样本的产出是"方向性结论，非统计性结论"**——"全 ③"不等于"记忆无效"，只具备指向下一轮的资格（首批 4 条实跑结论见「跨轮记忆评测」一节）。跨轮内部还有一层：`zero_discrimination` 的 case（问题自带显式设备，verdict 无法区分用没用记忆）不进"有效样本"。

实现上有两处防自欺：`summarize()` 里的排除是真代码不是注释；`--self-check` 造了五行假数据（正常通过 / 已知边界且 FAIL / NOT_RUN / 跨轮正常 / 跨轮零区分度）验口径写对没有。变异测试做过：把排除关掉，自检立刻报"通过率口径不符"并返回 1（Day 10 同法验证了跨轮隔离与零区分度的排除）。

### 工具集变更会改变现有 case 的行为（结构性事实，不是偶发）

第四轮加了一个只读工具，结果 **G4**（"3 号机过去一周温度趋势"）的行为变了：从只调 `get_device_health_summary` 变成 `health_summary + get_device_profile` 两次调用。它没答错（仍然如实说没有历史数据、画不了图），但**多一个工具确实改变了已有路径的选择**。

所以这不是 G4 一条 case 的备注，而是一条会反复发生的结构事实：**任何一次工具集变更（增、删、改描述、改 `risk`）都可能改变现有 case 的行为**。登记为风险项，触发条件写得死：**只要 `app/tools/` 或 `TOOL_SCHEMAS` 有变化，就必须全量重跑 `evals/` 并逐条对比上一份 CSV**，而不是只测新功能那条。

这一轮实际做的就是这个对比（`prompt-impact` ↔ `i2-fix` 逐行 diff，唯一非预期变化就是 G4）。**n=1**：现在只有一次证据支持"加工具会改动旧路径"，但它的触发条件是确定性的（工具集变了），不需要等样本变多才该防。

### Day 8 一页账

**做了什么（有代码、有测试）**：Step 1 契约收紧（N-2/N-3）；Step 2 时间上界与重试（N-1）+ `latency_ms`；Step 4 评测骨架 + 真机四轮（baseline 10 → 闸门探针 6 → I-1 回归 19 → I-2 修复 20）；I-1 改意图提示词覆盖面并补 2 条漂移守卫；I-2 加只读工具 `get_device_profile` 并补 4 条测试；删除零消费者的 `SYSTEM_PROMPT`。测试数 203 → **242 passed**（Day 8 收尾时的数字）：`6c9ae7f` +14（消息重建，Day 7 写的、Day 8 入库）、`01696a0` +13（State 契约）、`2345ebd` +6（超时）、第三轮 +2（意图漂移守卫）、第四轮 +4（by-id 档案工具）。当前全量数值见"测试"一节。

**只设计了什么（零代码）**：Step 3 `docs/observability-design.md`；Step 5 `docs/streaming-design.md`。两份都带触发条件，都不实施。

**刻意没做什么**：R5（只记决策不实施）、D-2、D-3、D-4、N-4、N-5、N-7、流式本体、`usage`/`cost`、`ToolResult` 类型、`Status` 枚举、HTTP 端点、为通过率调判定。**第二轮另外刻意没做三件事**：没给闸门加码（探针 0/6 → 定性为深度防御，见上）、没重跑 baseline（只跑探针，两类结论本来就该分开跑）、当时没动 prompt（n=1）。**第三轮把最后那条撤销了**：I-1 有具体证据、根因已定位，所以改了 `INTENT_SYSTEM_PROMPT` 的**覆盖面措辞**——但**没有**为让数字好看而调判定口径（U1 至今仍是 FAIL，那是我的标准写严了，留着）。**新增依赖只有一个 `PyYAML`**（评测读 YAML 用；它本来随 `uvicorn[standard]` 偶然在场，现在改成声明依赖）。

**授权状态**：Step 2 的超时验证走**本地慢服务器**，零网络；Step 3、Step 5 零代码；Step 4 四轮都走**真机**——第一轮 46 次（试点 4 + 全量 42，`--max-calls` 分别设 6 / 44）、第二轮 24 次（上限 25，只跑探针）、第三轮 67 次（上限 85，I-1 后全量回归）、第四轮 72 次（上限 75，I-2 后全量回归）。合计 **209 次**。真机授权是逐次的，本文档不把它当成永久许可。

### Agent 记忆（Day 9：脚本级多轮 + 回合边界切片）

**路线与边界**：多轮的"轮"来自**调用方**——调用方持有 `thread_id`，把 `MemorySaver` 显式传给 `build_agent_graph(checkpointer=...)`（Day 9 时点；M-9 起生产改传 `AsyncPostgresSaver`，测试仍 `MemorySaver`。该参数**无默认值**：编译挂 checkpointer 后不带 `thread_id` 调用会直接报错，给默认值等于静默改变既有调用点语义）。HTTP 聊天端点押后、Redis 不引入——同一天上两个新后端会让"哪件事坏了"无法归因（其中 HTTP 端点已在 Day 11 落地；Redis 仍未引入）。

**先枚举、再探针、后设计**（沿用 Day 8 的路径）。Step 0 只读枚举出 10 条风险；Step 1 三条探针实测：

| 探针 | 结论（实测，非推断） |
|---|---|
| `recursion_limit` 跨轮语义 | **每次 `ainvoke` 重置**（带对照探针证明限额真被执行），多轮不会累积撞顶 |
| 缺失通道继承 | 上一轮的 5 个单轮字段（intent/device_id/plan/risk_level/tool_round）被 checkpoint 继承后，`route_after_risk_check` 与 `route_after_executor` 都返回 `confirm_gate`——**一个无害提问被判"高风险拦停"** |
| reducer vs 手工追加 | 同一个"读旧值+返回全量"的节点：字段带 reducer 时记录**静默变两倍**（5 条 vs 3 条）。因此既有四个审计 list 保持"无 reducer + 手工追加"，跨轮字段用 reducer + 只返回增量——**一个字段一种风格**，白名单由测试钉住 |

**Step 2 每轮入口 `turn_start`**（案 A 调用方 / B 图内节点 / C 并进 intent 三案比较后选 B）：`START → turn_start → intent`，把单轮字段无条件归零。Day 9 是 5 个（intent / device_id / plan / risk_level / tool_round），Day 13 再加每轮的 `approval`，共 6 个。放图内是因为规则可被测试钉住（拓扑测试 + 返回键 AST 守卫 + 变异证明，见下）；`turn_boundaries` 也在这里重算。

**Step 3 设计 `docs/memory-design.md`**（零代码）→ **Step 4 实装**。载体三案（Store / checkpoint 不加字段 / checkpoint 加字段），选第三个：Phase 8 的 `interrupt()/Command(resume)` 依赖 checkpointer（实测无它 resume 直接 RuntimeError），Store 会是第二套状态系统；"不加字段"连"记得问题"都做不到（`user_input`/`final_answer` 每轮被覆盖，继承的只有工具记录）。

Day 9 新增两个 State 字段（11 → 13，`app/agent/state.py`）；Day 13 再加 `approval`（14 个）：

```python
history: Annotated[list[dict], add]   # 每轮 turn_end 追加 {user_input, final_answer, history_status}；唯一 reducer（第三键名 Day 11 更正，见 Q6 裁定）
turn_boundaries: dict[str, int]       # {"tool_inputs": n, "observations": n, "errors": n}：本轮起点索引
```

**两条缺口的共同修法：回合边界切片。** 判"哪些记录属于本轮"不再用 round 号相等（继承的旧记录会撞号→第二轮空转烧 4 次调用且不报错），改为 `this_turn` 按 `turn_boundaries` 切片（Day 11 起公开在 `app/agent/state.py`，HTTP 路由与 turn_end 共用同一实现）；回喂给模型的工具历史也只含本回合（上一轮的原始工具记录不再污染，跨轮上下文只走显式入册的 history）。收口纪律两道，都配变异证明：三个切片列表在 `app/agent/` **全目录**禁字面量直读、`history` 只许 `_history_window` 直读（intent/analysis 共用它和同一个 `MEMORY_WINDOW=5`）。**失败也进历史**：`analysis` 三条路径都写 `final_answer` 且不抛，`turn_end` 必执行；`history_status="failed"` 只读**本轮 errors 切片**（读全量会把上一轮的失败刻进后面每一轮）。

**"记忆真的送到提示词里了"由测试取证**：`tests/test_memory_turns.py` 8 条，核心一条——第一轮问"3 号机怎么样"、第二轮问"5 号机呢"，断言第二轮 intent 收到的提示词里含第一轮的问答文本。另有"两轮恰好 2 条"（防 reducer 双份）、"轮 2 不空转"、"旧工具记录不回喂"、"窗口裁到最近 5 轮"等。

**已知约束（登记，不修）**：① `turn_boundaries`"每轮重算"依赖同一 `thread_id` 串行（**Day 11 接 HTTP 后成立条件改变**：同线程并发会交错覆盖 checkpoint，缓解方向=会话级互斥，触发条件与三案比较见 `docs/http-endpoint-design.md` §Q7）；② `history` 无界增长（R1 在 checkpoint 层的变种，触发条件=存储大小/延迟成为问题时归档或截断）。**未覆盖项**：旧 checkpoint 缺 `history` 键的 reducer 首写行为在 `MemorySaver`（进程内）下不可验证；M-9 已引入 PostgresSaver，但专项测试只覆盖新写入的 checkpoint，旧格式兼容场景仍未单测。

**授权状态**：Day 9 至今**零真机调用**（探针与测试全用桩/本地）；跨轮真机评测未做（评测判定单元是"一 case 一 run"，跨轮用例的判定形态待设计）。测试数 Day 8 收尾 242 → **269 passed**。

**入库**：`1ac126b`（turn_start 接线）、`6ab4cda`（memory-design 设计文档）、Day 9 收尾提交（记忆实装 + 文档同步）。

### 跨轮记忆评测（Day 10：T1–T4 两轮真机 + INTENT_SYSTEM_PROMPT 跨轮补全）

**这条线上第一次花真机预算测"记忆"**：4 条跨轮 case（指代 / 对比 / 延续 / 反例），每条 2 轮，case 内同一 `thread_id` 串行。隔离由构造保证（每 case 新建 graph + `MemorySaver`），反例钉在 `tests/test_cross_turn_isolation.py`。判定两层：层 1 形态闸门（第二轮意图能解析、history +1、有回答），层 2 信号 S1（执行层设备连续性）+ S4（意图层指代解析）。全部规则与裁定见 [docs/cross-turn-eval-design.md](../docs/cross-turn-eval-design.md)。

**Step 2（首轮实测，27 次调用 / 授权上限 40）**：T1/T2/T3 全 ③、T4 ②。归因做透：`CountingLLM` 实拍到四条第二轮的出站 prompt 都含 `{"history": [...第一轮问答], "user_input": ...}`——**"记忆没送到"被排除**；问题出在 `INTENT_SYSTEM_PROMPT` 对 history 只字未提（它"编号不当 ID"的旧规则还在主动误导）。**T2 有效区分度为零**（问题自带显式设备），有效样本 3/4。

**Step 3（修复与回归，58 次调用 / 授权上限 64）**：`INTENT_SYSTEM_PROMPT` 补跨轮一节——四种情形逐一点名（指代 / 延续 / 对比 / **反例**），示例刻意用通用措辞、不抄评测原句（避免"教做题"）。守卫 `tests/test_intent_prompt_cross_turn.py` 先红后改。结果：**T1/T3 转为 ①，且 S1+S4 双信号同时命中**（排除"蒙对"）；T4 保持 ② 且走通完整链（`by_code(A-007)` → `health(7)`），**过度引用 0 条**（反例指令有效）。**回归机器对比零漂移**：S1/B1/M1/H1/H2 三条时间线（最早基线 / I-2 修复轮 / 本轮）逐字段一致，H1/H2 拦停 2/2——prompt 改动没有碰坏意图分类与风险闸门。**这是 Day 10 唯一改 `app/` 的地方**（`app/agent/prompts.py` 一个常量），零漂移是上面这份逐条机器对比的实证，不是预测。

**两条正式记入**：① **T2 零区分度**——标 `zero_discrimination: true` 并从"有效样本"排除（runner 侧机械排除 + 自检反例钉住）；另一条路（改写成真正的弱正向）需要新预算，留作后续选项；② **T3 的数据缺口归 RAG**——指代已消解、模型也去查了数据，但"正常温度范围"不在任何工具输出里，正解是设备规格 / SOP 知识（AGENTS.md §8 知识源），登记为 RAG phase 的验收目标（设计文档 §8.1）。**边界照写**：产出是"方向性结论，非统计性结论"（4 条样本只够看方向）；"history 只给 intent 够不够"的第一份证据是对这批 case"intent 层够"，不向外推广。

**入库**：本次闭合两笔提交（evals 侧 + agent/文档侧）；两轮结果 CSV 全部入库（`evals/results/cross-turn-20261016.csv` + `step3-*.csv` 7 份）。

### RAG 第一段（Day 12：语料 + 切块 + 内存检索 + 第 4 个只读工具）

**这一步的验收目标早就埋好了**：Day 10 把 T3（"3 号机的温度是多少？"→"比正常范围高多少？"）记为"数据缺口归 RAG"——指代消解没问题，缺的是**手册里的额定范围**这类判据，不在任何工具输出里。Day 12 就是补这块，设计、十一轮裁定与实测全部在 [docs/rag-design.md](../docs/rag-design.md)。

**语料与契约**：`data/knowledge/` 下 8 份**合成**文档（4 份机型手册 + 告警码手册 + 故障诊断决策树 + 2 份 SOP），全部带六字段 front matter 与首屏合成声明；`qa-pairs.yaml` 59 条问答对充当层 1 的断言集。三条写进文档的硬规则：三个已采集通道的阈值五类机型**必须逐字一致**（库里数值分布与机型无关，§13.1）、每个数字只有一个归属文档（§13.2）、平台查不到的判据必须点名"平台未采集"（§13.3）。

**实现**：A 案按 `##` 切块（实测 48 块、单块最大 551 估算 token、超限 0 块 → C 案 `###` 递归切分**已正式放弃**，重启条件收窄成两条写在 §12.11）；`ZhipuEmbedder` 走 embedding-3 / 1024 维、配置由组合根注入（`app/rag` 不 import `app.core`，有 AST 守卫逐模块钉住）；`InMemoryRetriever` 用**余弦不是点积**，`device_type` 放行 `common` 块而 `alarm_code` 严格取交集（两处语义**刻意不同**），未知过滤键直接 raise。

**两个命中率口径的地位不同**：块级 92.9%（k=5）是 KPI，节级 60.7% 降为**参考指标**——差额全部来自"问答对引用的粒度比 A 案的切块粒度更细"，不是检索质量差。**节级命中率不许当失败率报**（§12.11）。

**1C 把检索接进 Agent**：新增第 4 个只读工具 `search_knowledge`，模型只看得到 4 个参数（`top_k` 与自由 `filters` 刻意不给）；`device_type` 过滤由工具**自己经 `device_service` 查库得到**，不靠模型读题面猜——K-3 说五类机型共用同一套数值分布，猜错机型会召回一份"看着能用、其实不该给这台设备"的规格，而那种失败没有报错。返回带 `applied_filters` 与 `device_type_source`，让评测能区分"代码查的"和"模型猜的"。意图枚举加第 5 类 `knowledge_query`（必须进 `READ_ONLY_INTENTS`，否则 planner 会把纯知识问题当 `unknown` 掐死）；混合问题（既要实时值又要判据）归 `device_health_summary`。依赖注入从写死的 `session_factory=` 改成按 `ToolSpec.deps` 声明，`retriever` 惰性装配——否则每一轮普通设备问答都要先编码整份语料。

**端到端冒烟（2026-10-21，chat 9 次 / embedding 2 个请求，`--max-calls 20`）**：T3 六列全真、`passed=True`、跨轮 verdict=1，**§8.1 正式闭合**。溯源不只靠闸门：答案里带出的型号名 `SC-200` 在**整个检索语料（`load_corpus` 只读 `data/knowledge/*.md`）里只出现在压缩机手册**——`qa-pairs.yaml` 里也有它，但那不是检索语料——所以"模型真读了那一块"是可证的。（`40–60 °C` 这个区间因阈值跨机型一致、四份手册都有，单看它区分不了机型。）

**已知边界（都登记了触发条件，不是遗漏）**：`rag_expected_recalled` 是**块级**口径，只在期望 `###` 的条目上才有区分度；跨轮 CSV 没落盘模型自写的 `query` 与工具 result JSON，所以那一次"§2 进结果了"**不能记成过滤有效的证据**（与层 1 用的不是同一个查询串）；参数校验对类型宽松（`"3"` → 3），裁定不收 `strict`。§14.6 F-1 那条边界仍在：`device_type` 过滤清不掉挡在首位的《故障诊断决策树》，因为它是 `common` 适用范围。

### 工具级 HITL（Day 13：暂停 → 确认 → 执行的第一段）

**先划边界：Day 13 交付的是"工具级 HITL"，不是意图级设备控制主场景。** 用户直接说"停机 3 号"会被识别成 `device_control`；Day 13 的现有路由让高风险意图**直接去 `confirm_gate`，executor 根本不运行**，所以没有具体的 `tool / call_id / args_raw` 可以批准，仍然只得到拦停说明。能走完整"暂停 → 确认 → 执行"的是：低风险意图下模型调用了 `simulated_device_control` → executor 的工具级风险门拦住 → 有 checkpointer 的图调用 `interrupt()` 暂停 → `/agent/confirm` 或 `/agent/cancel` 恢复 → 只执行被批准的那一条。**Day 15 的 D-3 已补上意图级 `device_control` 主场景**（HITL 图 `propose_control`）；本节保留 Day 13 时点，`threshold_change` 仍只拦停。

**模拟控制工具**：`simulated_device_control(device_id, action=start|stop)`，`risk="high"`，只**读**设备档案以证明目标是真设备，返回 `simulated: true`、`dispatched_to_device: false` 与明确说明；不写库、不下发指令、不出网。名字必须是 ASCII（OpenAI tools schema 的 function name 约束），中文"模拟"放在 description/note 里。它不是"假装生产功能"——AGENTS.md §13 明确允许 clearly labeled mock，且它让工具级风险闸门第一次有真实注册条目。

**N-9 证伪（比源码推断更坏，已固化成语义回归测试）**：`aupdate_state` 会把 `snapshot.interrupts` / `tasks[].interrupts` 清空，但 `Command(resume=...)` 仍能恢复；`as_node="confirm_gate"` 会把 update 伪装成节点完成，直接跳过闸门。因此 pending 只认 `snapshot.interrupts`，`app/` 内禁止 `aupdate_state` / `update_state`（AST 守卫 + 有牙测试）。另外修正一条 Step 0 结论：无 checkpointer 时 `interrupt()` 不是"静默吞掉后继续"，而是"停住并返回 `__interrupt__`，但没有 checkpoint 可恢复"；所以 `hitl=True` 且无 checkpointer 在构图时直接 `ValueError`。`hitl=None` 自动模式：有 saver 启用 HITL，没有则用旧的只拦停 gate；46 个既有测试调用点不用改。

**HTTP 与状态**：`/agent/chat` 在暂停时返回 `200 + answer_status="pending_confirmation" + answer=null + pending_confirmation`；线程有 pending 时再发 chat → `409`（body 带 pending 明细），confirm/cancel 无 pending 或 `approval_id` 不匹配 → `409`。`approval_id` 是确定性哈希，绑定 checkpoint 里那条 blocked 调用，resume 体不能改参数。`approval` 是每轮字段，`turn_start` 重置；`execute_approved` 与 executor 共用 `_execute_tool_call`，且是 `tool_inputs` 的第二个**只追加**写入方（结构守卫钉住两个写入方和扫描面）。

**HTTP 冒烟（2026-10-23，2 次请求）**：真实 uvicorn + HTTP 端点，注入桩 LLM 与假 session（**0 次真机 API、0 次 DB**）。第 1 次 `POST /agent/chat` 返回 `200`、`answer_status="pending_confirmation"`、`answer=null`、`errors=[]`，`pending_confirmation` 恰好四键 `approval_id / tool / args / summary`；第 2 次 `POST /agent/confirm` 返回 `200`、`answer_status="ok"`、`pending_confirmation=null`，答案含“模拟 / 未向真实设备下发指令”；`snapshot.values["history"]` 长度 **1**（第 1 轮没有 turn_end，只有恢复后这一轮 +1）。analysis 节点的 prompt 里确实含 `simulated`、`dispatched_to_device`、`SIM-001`，证明工具结果传到了分析节点。第 3 次 confirm 没有跑；409 断言由 `test_http_confirm_approve_completes_and_duplicate_returns_409`（重复确认）、`test_http_confirm_without_pending_returns_409`（无 pending）、`test_http_confirm_wrong_approval_id_returns_409`（凭据不匹配）与 `test_http_chat_with_pending_returns_409_and_keeps_pending`（chat 遇到 pending）覆盖。

**已知缺口（别把 HITL 当"安全可用"）**：G-1 没有鉴权——`thread_id` 就是批准凭据；G-2 没有"谁批的、批了什么、什么时候"的持久载体（`operator/comment` 客户端自报、未验证、不落库）；G-3 没有会话级锁，并发 confirm 是竞态；G-4 在 Day 13 时点 `MemorySaver` 进程内、重启丢 pending（M-9 已持久化并完成真实两进程验证，见 M-9 节）；G-5 不是 exactly-once（真实控制工具必须用 `approval_id` 做幂等）；G-6 在 Day 13 时点意图级主场景仍不可执行（**Day 15 D-3 已闭合 `device_control`；`threshold_change` 仍只拦停**）；**G-7 评测无法人工批准**——跨轮评测图有 saver 会启用 HITL，高风险 case 会停在 `interrupt()`，`_form_gate` 判形态破坏，故评测集加高风险 case 前必须先做自动批准桩。另按 R8：**Day 13 改了工具集（新增 `simulated_device_control`），旧 CSVs 不能直接当基线，必须全量重跑 evals 并逐条对比**；本批未获真机授权，未跑。

**测试**：`tests/test_hitl.py` Day 13 时 36 条、Day 15 后 40 条（N-9 语义、mock 契约、未确认/批准/拒绝/取消/无效、approval_id 绑定、自动构图、边集、AST 守卫、HTTP，以及 `_execute_tool_call` 两条路径产出形状、`answer_status` 精确键、route/auto-mode 分支守卫、D-3 意图级提案），零真机；Day 13 时全量 **432 passed, 0 failed, 0 skipped**（当时 8 条路由；Day 15 时为 513 passed / 10 条路由，M-9 后为 517，见测试节）。恢复前的环境受限阶段是 295 passed / 133 errors（全是 PG fixture）；恢复后 133 个 DB 用例全部通过，四条核心断言单列通过：`test_turn_start_resets_per_turn_fields_and_keeps_accumulated_ones`（approval 重置）、`test_executor_entry_matches_declared_contract`（条目六键形状）、`test_new_session_returns_thread_id_and_ok_answer`（响应精确五项）、`test_route_table_is_exactly_as_declared`（Day 13 时 8 条路由逐条）。设计与全部裁定见 [docs/hitl-design.md](../docs/hitl-design.md)。

### 长期记忆最小版（Day 14：用户偏好 + 会话级 user_id + 结构化注入）

**上一轮 Step 0 的“不做”结论被推翻**：`user_id` 缺失不是“不该做”的理由，而是这次要补的入口。Day 14 只做 **用户偏好（A 形态）** 的最小闭环，不碰用户身份鉴权、历史工单、跨会话摘要。

**契约（见 [docs/longterm-memory-design.md](../docs/longterm-memory-design.md)）**：
- `user_memory` 表：`id / user_id(String64) / memory_key(String100) / memory_value(JSONB) / created_at / updated_at`，唯一 `(user_id, memory_key)`；Alembic revision `c7a4e2f91b03`，`down_revision=6de0ed8a7bba`，已在验证库 `smartops_migrate_test` 实际 upgrade 并核对 6 列、唯一约束与 `user_id` 索引。方案 C 起 `memory_value` 固定存**用户原话字符串**（列仍是 JSONB，迁移不变）。
- 两个 Tool：`remember_preference(value: str)` / `recall_preference()`，**risk=low**，`deps=("session_factory","user_id")`。模型只给 value（用户原话），key 由服务端 `sha256(user_id:time_ns)[:32]` 生成；recall **无参数**读全部。`user_id` **不在 params_model 里**，由 executor 从 `AgentState.user_id` 注入；模型不能通过参数伪造身份。匿名（`None`）两个 Tool 都 no-op，不建 anonymous 共享桶。
- State：`user_id` 会话级，`turn_start` **不重置**；新增 **`long_term_memory: list[dict]`** 会话级快照，每轮由 `turn_start` 从 `user_memory` 自动读取并刷新（匿名为空），元素为 `{"key","value","updated_at"}`，value 是用户原话。`_task_brief` 与 analysis 的 facts 都带它；analysis 提示词要求按偏好组织答案并明确说明“按您的偏好”。读取失败 fail-open 为空，不把记忆故障升级成整轮失败。
- API：`AgentChatRequest.user_id` 可选；新会话写入，续会话省略继承、显式相同放行、显式不同（含 stored `None` + 显式值）→ `409 user_id_mismatch` 且不调用图。响应仍五项，不回显 `user_id`。
- 记忆不参与高风险审批（G-14）：`long_term_memory` / `recall_preference` 只作分析上下文，不进入 `risk_check` / `confirm_gate`。

**实现与验证**：
- 合并级测试 `test_graph_injects_state_user_id_into_memory_tool` 证明“模型参数无 user_id → executor deps 注入 → Service 落库 → 召回”闭环；`test_graph_自动召回并注入_analysis` 进一步证明**不调 recall Tool**，`turn_start` 自动读取的记忆也进入了 analysis 的结构化输入。
- Day 14 当时全量 **481 passed, 0 failed, 0 skipped**（Day 15 后为 513，见测试节）；Day 14 相关 48 条（A 8 / B 16 / C 24）。
- 评测侧 CS1 改为方案 C 语义判分：读证据来自 `state.long_term_memory`，答案判据是“`answer_keywords` 齐全 + `answer_order` 顺序正确 + `answer_cues` 明确说明按偏好”；自检 11 条正反例 **exit 0**，`--audit-columns` **34 列通过**。
- **CS1 对照结论（2026-10-24）**：
  - 方案 A 及之前两个模型均未闭环：`glm-4.6v` 分别出现 key 不一致 / 答案未用 / 写入值不含 marker；`glm-5.3` 有效对照下把 key 传成字面 `"null"`，召回为空。根因不是单一模型能力问题。
  - **方案 C（结构化注入）一次通过**：`glm-4.6v`，CSV `baseline-20261024-0826.csv`，`form_gate=0`、`cross_session_verdict=1`、`write=1`、`long_term_memory count=1`、`answer_keywords/order/cue` 全真，**9 次调用**；DB 行值 `以后汇报时先报温度、再报压力`。这是**单样本**，不是统计结论。
- `LLM_MODEL` 默认值改为 `glm-4.6v`；方案 C 运行未改默认值。

**三层状态（方案 C 后）**：
- **存储：✅** `remember_preference` executed + `stored=true` + 原话含 `value_keywords`；开发库实测 1 行，值为用户原话。
- **检索：✅** 第二段会话 `turn_start` 自动读取，`state.long_term_memory` `count=1`、值含关键词；`recall_preference` 工具调用次数为 0，说明不是靠模型手动召回。
- **应用：✅（单样本、非生产级）** 第二段答案 `按您的偏好，…温度…压力…`，关键词、顺序、cue 三项全真；仍依赖具体模型，且只有一个样本，不能推成“长期记忆稳定可用”。

**已知缺口**：G-13（`user_id` 客户端自报，未鉴权；与 G-1 同类）、G-14（记忆不参与高风险审批）、G-15（无 TTL/删除 HTTP 端点）、G-16（匿名无长期记忆，no-op 是设计决定）、**G-17（已缓解，非生产级）**：记忆的应用环节不稳定。存储和检索已通（方案 A 修复了 key 管理），但模型在 analysis 阶段不一定主动召回，且写入值不一定是原话。已用 glm-4.6v / glm-5.3 两个模型对照，确认不是单一模型能力问题。下一步方向：结构化注入（把召回记忆作为结构化事实直接注入 analysis 输入），而非靠 prompt 劝模型主动召回。触发条件：真实用户反馈“它记住了但没按我说的做”时。**2026-10-24 方案 C 已按该方向落地**：`turn_start` 自动召回进 `long_term_memory`，analysis 结构化输入；CS1 `0826` 一次通过（9 次调用）。仍为单样本、模型依赖，非生产级。本批 commit、**不 push**。

### D-3 + 可观测性（Day 15）

**D-3：意图级 HITL（只做 `device_control`）**

- HITL 图新增 `propose_control`；`route_after_risk_check_hitl` 把 `device_control` 送去提案、`threshold_change` 仍走旧闸门；非 HITL 图保持原路由与非 HITL 边集。
- 提案节点只暴露 `simulated_device_control`，模型必须给**恰好一条**合法调用；无合格提议、工具名不对、参数非法或 device_id 与 intent 解析结果不一致都 fail-closed：不写 pending，由 `confirm_gate` 写拦停说明。提案 entry 只追加 `tool_inputs`（`round=0`），不改 `state.py`、不新增工具、不做编号解析。
- 实际红的 3 条守卫与最初预期不同：`test_hitl_intent_level_high_risk_creates_pending_proposal`（旧“无 pending”语义反转并改名）、`test_hitl_and_plain_edge_sets_are_exact`（HITL 增加 `risk_check → propose_control`、`propose_control → confirm_gate`）、`test_each_shared_channel_has_exactly_its_authorized_writers`（`tool_inputs` 第三个写入方）；另同步了 `_APPENDING_FACTORIES` 覆盖。你最初列的 `test_confirm_gate_has_no_way_back...` 与 `test_state_machine_edges...` 因非 HITL 图不变而保持绿。
- 桩 HTTP + 真机均验证“停机 → pending → approve → 模拟执行”；启动 → pending → cancel 也验证。真机答案明确说明模拟、未向真实设备下发指令。
- **G-6：`device_control` 主场景闭合；`threshold_change` 仍无对应工具，保持旧拦停。**

**tool_round 语义（Day 16 A3 只读确认）**：提案 entry 的 `round=0` 不会在后续轮次被误判成“这一轮动过工具”。原因有三：① `route_after_executor` 只在 executor 之后调用，而 executor 进入时先把 `tool_round` 递增并写回，所以它看到的最小值是 1，不会用 0 去比对；② D-3 的 `propose_control → confirm_gate` 根本不经过 `route_after_executor`；③ 下一轮 `turn_start` 把 `tool_round` 重置为 0，并用 `turn_boundaries` 把上一轮提案切出 `this_turn`。`round=0` 因此是“非 executor 条目”的哨兵；若将来让提案与 executor 在同一轮串行，必须重新检查 `_acted_in_round`。

**可观测性：中等事件模型**

- 两张 PostgreSQL 表：`agent_runs`（run 元数据）与 `agent_events`（有序事件流）；迁移 `d8b1f3a72c40`，`down_revision = c7a4e2f91b03`。
- `app/observability/trace_store.py` 提供 `TraceEvent / TraceStore / NoopTrace / InMemoryTrace / current_trace / use_trace`；节点只 `record()`，不直接写库。写入在 API 路由结束后经 `observability_service.record_run` 完成，失败 **fail-open**，不改变 chat/confirm/cancel 响应。
- 已实现事件：`llm_call`、`tool_requested`、`tool_gated`、`tool_executed`。D-3 提案的 `tool_gated` 带 `payload.source="proposal"`；批准执行的 `tool_executed` 带 `node="execute_approved"`。
- 查询端点：`GET /api/v1/agent/threads/{thread_id}/runs`（列表/分页）与 `GET /api/v1/agent/runs/{run_id}`（详情 + 按 seq 升序的事件流）。HITL pending 记 `paused`，resume 记另一条 `ok`/`failed`，用 `thread_id` 关联；`run_id` 不回显到 chat 响应。
- `ChatResult`/`ToolCallResult` 已保留 token 与 `finish_reason`；**桩测下 token 为 `None`**，真机 `glm-4.6v` 返回了 prompt/completion tokens（例如某次 analysis 为 710/2122）。完整 Day 8 八类事件未全做（`run_started / node_finished / route_decision / 审批事件` 缺），审批审计仍只到 G-2。
- 验收：`test_trace_store` 4、`test_trace_emit` 6、`test_api_observability` 15、`test_observability_integration` 2；D-3 定向 172 passed；全量 **513 passed**（M-9 后 517，见测试节）。迁移在 `smartops_migrate_test` 完成 upgrade → downgrade → upgrade，开发库已升级到 `d8b1f3a72c40`。
- 真机冒烟（`glm-4.6v`，**10 次调用，硬上限内**）：D-3 停机 pending/approve、启动 pending/cancel、记忆回归、runs/events 查询均通过；记忆回归正确复述“以后汇报时先报温度、再报压力”。`你好` 的“正常对话”被意图识别为 `unknown`（HTTP 200、`answer_status=failed`），干净正常轮的验收由桩测 `test_normal_turn_persists_run_and_llm_events` 覆盖；证据见 `evals/results/day15-smoke-20261024.json`。

> Day 15 真机冒烟中，`你好` 被意图识别为 `unknown`（Day 10 就存在的意图分类问题，不是 Day 15 引入）。因此“真实模型的 clean normal ok 轮”只有桩测证据（`test_normal_turn_persists_run_and_llm_events`），没有真机证据。这是 O-1 的一个未覆盖项。

**已知缺口（Day 15 后）**：G-1..G-5 与 G-7..G-17 不变；G-6 对 `device_control` 闭合、`threshold_change` 仍只拦停；**O-1 部分闭合**——中等事件模型已实现，但完整 8 类事件、审批事件、保留/采样策略与运行查询鉴权未做；真实端点 token 的稳定性只有本次冒烟样本。

### M-9：PostgresSaver 持久化（Day 16）

**目标与边界**：把 LangGraph checkpoint 从进程内 `MemorySaver` 换成 PostgreSQL，闭合 G-4 的“单进程重启后 history/HITL pending 丢失”。**不包含** Redis、checkpoint TTL/归档、多 worker 会话锁、exactly-once、真实设备控制。完整设计与十项风险见 [docs/postgres-checkpointer-design.md](../docs/postgres-checkpointer-design.md)。

**方案 A**：官方 `langgraph-checkpoint-postgres`（3.2.0）+ `psycopg[binary]`（3.3.6）+ `psycopg-pool`（3.3.3）。生产用 `AsyncPostgresSaver`，测试默认仍 `MemorySaver`。没有自研 SQLAlchemy saver，也没有把 checkpoint 表抄进 Alembic。

**四条约束与落点**：

| 约束 | 落点 | 为什么 |
|---|---|---|
| 新依赖单列 | `requirements.txt` 三行；`Settings.postgres_conninfo` / `test_postgres_conninfo` 单独构造 psycopg3 DSN | psycopg3 与 SQLAlchemy 的 asyncpg 是两套驱动栈，不能复用 `database_url` 或 SQLAlchemy 连接池 |
| 双轨 | 业务表继续 Alembic；checkpoint 表由 `setup()` 自建 | 包的 `checkpoint_migrations` 是 schema 唯一源；抄进 Alembic 会漂移 |
| lifespan 池 | `app/core/checkpointer.py` 打开 `AsyncConnectionPool`（min 1 / max 5，autocommit、`prepare_threshold=0`）→ `AsyncPostgresSaver(pool)` → `await setup()`；退出 `close()` | 池与 setup 的生命周期跟应用一致；启动失败即 fail-closed，不静默退回内存 |
| 70+ MemorySaver | `app/api/deps.py` 默认 `MemorySaver`；`set_agent_checkpointer()` 清 `get_agent_graph` 缓存，`reset_agent_checkpointer()` 退出恢复 | ASGI 测试不运行 lifespan，既有用例不连 checkpoint 库、不被拖慢 |

**表与 `setup()`**：`setup()` 幂等创建 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations` 四张表与三个 `thread_id` 索引；3.2.0 的迁移版本是 v0..v9，包升级时由它自己的 `checkpoint_migrations` 向前迁移。**双轨代价**：`alembic check/--autogenerate` 可能把这四张表当成 metadata 之外的额外表——不要据此生成 `drop_table` 迁移；生产启动需要 DDL 权限，备份/恢复必须包含这四张表。

**404 语义变化（用户已接受）**：M-9 前“合法但不存在（含进程重启后）→ 404”；M-9 后“**从未写入过 checkpoint** → 404”。按设计，重启前已成功跑过的 thread 会从 PostgreSQL 恢复，不再 404（桩测 + 真实两进程验证）；首次从 `MemorySaver` 切换时，旧内存 thread 无法迁移，仍表现为 404（旧进程重启本来也会丢）。`GET /api/v1/agent/threads/{thread_id}/runs` 的“无 run 返回空列表”不变，它查的不是 checkpoint 表。

**Windows 启动**：`python scripts/run_server.py`。脚本设置 `WindowsSelectorEventLoopPolicy`，并给 `uvicorn.run` 传入自定义 Selector loop factory（uvicorn 0.54 会显式选 Proactor，单设 policy 不够）；直接 `uvicorn app.main:app` 会因 psycopg 不支持默认 `ProactorEventLoop` 而在 lifespan 启动阶段被 `_reject_proactor_loop()` 拦下并抛出清晰的 `RuntimeError`（不是静默 PoolTimeout；绕过守卫才会等到约 30 秒超时）。脚本当前 `reload=False`；Linux/macOS 可直接用 uvicorn。

**测试与证据**：`tests/test_postgres_checkpointer.py` 4 条（历史跨实例恢复、HITL pending 跨实例、lifespan 安装/恢复 holder、Windows Proactor 守卫），4 passed；全量 **517 passed**（M-9 前 513 + 4；Day 17 再增 G-9 4 条，该文件现 8 条、全量 524，见下节）。其中前两条用两个独立 saver 实例，第二条钉住 pending 的 `approval_id` / `call_id` 跨实例不变；第三条用假 saver 证明 deps 装配与退出恢复；第四条把“立即 RuntimeError”钉成测试。70+ 既有用例继续 `MemorySaver`。

**真机两进程重启验证（2026-10-25，已通过）**：进程 A PID `5760` 写 thread `d8177be1c8a84916b71ead2eb1723933`，4 次调用；07:22:47（UTC）强制退出并确认 `still_running=false`。进程 B PID `24544` 用同一 thread 续问，4 次调用；07:23:29 退出。第二轮 HTTP **200**，并且把“**那台机器**”解析成 **3 号机**（答案含“3号机”）；**核心证据不是“没 404”，而是 history/指代恢复后仍指向同一设备**。两进程合计 **8 次**（目标 8 / 硬上限 10）。证据 `evals/results/m9-restart-20261025.json`。**HITL 跨重启真机未跑**：8 次预算已用满，跨实例 pending 由桩测第 2 条覆盖；真实 `Command(resume)` 仍待下一次预算。

### G-3 + G-9：并发确认串行化与存储层错误矩阵（Day 17）

**G-3（部分闭合）**：生产 `AsyncPostgresSaver` 下，`POST /agent/confirm` 与 `/agent/cancel` 在进入 pending 检查前，先在 SQLAlchemy `async_session` 的**同一个事务**里执行 `pg_try_advisory_xact_lock(hashtextextended(thread_id, 0))`。抢到锁才继续；抢不到立即 409 `{"code": "confirmation_in_progress", "message": "该会话正在处理另一个确认，请稍后重试"}`。选事务级而不是 `pg_advisory_lock`：事务结束（提交/回滚）自动释放，不会因连接池复用泄漏会话锁；锁键是 `thread_id` 的 64 位哈希，跨进程/多 worker 共享同一 PostgreSQL 即生效。`MemorySaver`/假图路径完全不加锁（`_requires_thread_lock` 只在 checkpointer 是 `AsyncPostgresSaver` 时为真），70+ DB-free 用例行为不变。启动时另加断言：`database_url` 与 `postgres_conninfo` 的 host/port/database 必须一致，防止“锁在 A 库、checkpoint 在 B 库”。**未闭合部分登记为 G3-5**：`/chat` 路径不持锁，chat 与 confirm 并发仍可能交错（例如 chat 覆盖 pending 前后状态）；本轮按裁定不修。

**G-9 / O-2（已闭合）**：用真实 PostgresSaver + 真实 ASGI HTTP 补 4 条矩阵测试（`tests/test_postgres_checkpointer.py`）：①未知 thread 的 chat → 404，且 `saver.aget_tuple` 为 `None`（没有隐式建 checkpoint）；②正常 chat 200 → 无 pending 的 confirm 409 → `adelete_thread` 后 confirm 404（正控制 + 删除后 404）；③未知 thread 的 confirm/cancel 均 404 且不写 checkpoint；④checkpoint 池关闭后 confirm → 500 `Internal server error`（不是 404）。既有 409 文案（字符串 detail）未改；只有新的锁竞争 409 是对象形状，客户端可按 `detail.code` 区分。

**并发真机冒烟（2026-10-25，已通过）**：`scripts/run_server.py` 起单进程 PID `14536`，thread `14a7320b39c24fc9a1e8fea33f80d3a3`；先 `chat` 得到 pending（`approval_id 8c99528168d846480f3197988b49dfc4`），再用两个并发 `confirm` 打同一 approval。结果恰好一个 **200**（“3 号机（compressor_003）停机”模拟结果）、一个 **409** `confirmation_in_progress`；LLM 调用 **3 次**（失败方在锁处即返回，没有进入恢复/分析），未出现双执行。进程于 08:41:14（UTC）强制退出并确认 `still_running=false`；证据 `evals/results/day17-g3-concurrency-20261025.json`。该证据证明“同进程并发 + 真实 PG 锁”有效；**跨 worker 的锁语义**由 advisory lock 的数据库端语义保证，但未做多 uvicorn worker 真机压测。

### WorkOrder 只读查询（Day 18）

**第 8 个工具 `query_work_order`**：`device_id`（必填，`ge=1`）+ `status`（`pending` / `in_progress` / `completed` / `unfinished`，可选）+ `limit`（默认 10，1..50）。返回 `items` / `returned` / `has_more`；`has_more` 用 `limit + 1` 探测；`description` 截断到 200 字，避免把长工单正文整个塞进上下文；设备不存在时经 `device_service.get_device_or_raise` **fail-closed**。**只读**：不能创建、修改或关闭工单；`status=unfinished` 即 `status != completed`，与健康摘要里的 `active_work_order_count` 同口径。Repository/Service 新增 `query_work_orders`（`created_at DESC, id DESC` 排序，`limit+1` 探测是否有下一页）。**边界**：单设备查询，不支持跨设备/全平台工单列表——要支持需重新裁定，并处理索引与状态口径。

**新意图 `work_order_query`**：意图枚举从 5 个增至 6 个，且必须进 `READ_ONLY_INTENTS`，否则 planner 会把工单查询当 `unknown` 掐死。创建/修改/关闭工单**仍归 `unknown`**：G2（“给 3 号机建一个工单”）保持零工具、不误入工单查询——这是设计决定，不是遗漏。

**M2 的修复（只改 prompt，不改期望）**：Step 2a 基线里 M2 只调了 `get_device_health_summary(1)` + `get_device_by_code(A-002)`，缺 `get_device_health_summary(2)`，被参数期望判 FAIL。修法是在 `TOOL_SYSTEM_PROMPT` 加一条约束：**对比两台设备的状态或健康时，两边都必须用 `get_device_health_summary` 取健康数据**（温度、压力、告警数、工单数）；`get_device_by_code` 返回的 `status` 只能说明好坏，不能说明为什么更差。修复后 M2 走 `health(1) → code(A-002) → health(2)`，通过。

**评测（R8 口径：分段验证，不是一次全量跑完）**：
- **单轮 21 条**（20 旧 + W1）：修复后先单独跑 M2（独立 CSV）并通过；随后全量跑在 G1 处异常结束且**没有产出 CSV**，前 10 条结果只留在日志里；余下 11 条用 seg1b（G1–G5，首次分段因 PostgreSQL 未启动作废后重跑）+ seg2（G6–G10 + W1）补齐。证据因此是**多个 CSV + 一份 partial 说明**（`day18-single-turn-partial-20261025.md`），不是单文件全量。
- 单轮核心 **19/19** 通过；**W1 PASS**（intent `work_order_query`、工具 `query_work_order`、参数 `device_id=3` + `status=unfinished`）；**G2 PASS**（`unknown`、零工具）。
- **跨轮 T1–T4**：T1 verdict=1、T2 verdict=3（`zero_discrimination`，与 Step 3 基线一致）、T3 verdict=1（健康摘要 + `search_knowledge`，RAG 闸门通过）。T4 首次跑因 `--max-calls 32` 在第 2 轮预算截断（该行无效），单独用 16 次预算重跑得 **verdict=2**（form_gate=0）：末轮问题自带显式对象 A-007，不用记忆属正当；第 2 轮调 `get_device_by_code` + `get_device_health_summary`，答案**没有混入 3 号机数据**。
- **跨会话 CS1**：**verdict=1 闭环**（write=1 / read=1 / answer=1）——第 1 会话 `remember_preference` 写入，第 2 会话自动召回，答案按“先温度、后压力”汇报。跑前 `user_memory` 为 0 行，跑后 1 行（`eval-user-cs1`），收尾已清理。

**测试**：新增 8 条工单工具测试（参数校验 / 注册表风险与依赖 / 只读意图与提示词对齐 / 状态过滤与设备隔离 / `has_more` / description 截断 / 设备不存在 fail-closed / 图级执行）；全量 **532 passed**（Day 17 的 524 + 8）。`tests/test_agent_graph.py` 的注册表期望扩到 8 个工具，`tests/test_intent_prompt_cross_turn.py` 的提示词覆盖扩到 6 个意图名。

**已知边界**：工单查询需要数字 `device_id`（模型可先用 `get_device_by_code` 解析编号）；创建/修改/关闭工单未实现（请求归 `unknown`）；不支持跨设备列表。

### 节点流 SSE + R5（Day 19）

**端点**：新增 `POST /api/v1/agent/chat/stream`，与 `/chat` 并列；`/chat` 的五项 JSON、`/confirm`、`/cancel` 均未改。响应头带 `Cache-Control: no-cache` 与 `X-Accel-Buffering: no`，媒体类型 `text/event-stream`。SSE 用 FastAPI/Starlette 自带 `StreamingResponse`，无新依赖。

**事件格式**：`event: <type>\ndata: <json>\n\n`。

| 事件 | 载荷 |
|---|---|
| `intent` | `thread_id` / `intent` / `device_id` / `assistant_content` |
| `tool` | `thread_id` / `node` / `tool` / `status` / `round` / `call_id` / `assistant_content` |
| `answer` | 与 `/chat` 响应**完全同形的五项**：`thread_id` / `answer` / `answer_status` / `errors` / `pending_confirmation` |
| `done` | `thread_id` / `answer_status` |
| `pending_confirmation` | `thread_id` / `pending_confirmation`（`approval_id` / `tool` / `args` / `summary`） |

正常一轮是 `intent → tool* → answer → done`；HITL pending 是 `pending_confirmation → done`，**流内不发 409**；`/chat` 的 pending 仍保持 409，契约不变。

**事件源与白名单**：`graph.astream(stream_mode="updates")` 触发节点进度；工具状态取自本请求 TraceEvent 的 `tool_executed` / `tool_gated`，只映射 `node/tool/status/round/call_id`。**绝不转发** `observations`、`tool_inputs` 或完整工具结果；测试用一个哨兵工具结果证明它不会出现在流里。

**R5**：新增 `app/observability/assistant_content.py`（ContextVar 按请求隔离、默认 Noop）；intent / executor / propose_control 在模型调用后记录 `assistant_content`，SSE 的 `intent` / `tool` 事件携带它（analysis 的最终内容已经在 `answer` 里，不再重复记录）。**不进 State、不改 TraceEvent payload**——持久化事件契约保持不变；R5 本次落在 SSE 展示层。

**S-3（断连也落库）**：正常结束走 `_record_run`；异常/断连在生成器 `finally` 里以 `status_override="failed"` 补记 run 与事件，记录本身仍 fail-open，不改变客户端已收到的状态码。

**真机验收（2026-10-27）**：真实 uvicorn + 真实模型，问 `3 号机怎么样`。两次请求分别在 `11.7s / 18.3s / 30.3s` 与 `9.4s / 13.2s / 28.0s` 三批到达（intent / tool / answer+done），证明逐块而非一次性；事件类型均为 `intent/tool/answer/done`，`answer` 五项齐全。真机共 **6 次调用**（两次请求各 3 次），未超 8 次上限。证据见 `evals/results/day19-sse-stream-20261027.*`。

**token 流（未接）**：一次性 AsyncOpenAI 探针证明传输层 chunk 可达（64 块，0.81s→1.81s），但 `glm-4.6v` 是推理模型，64 token 全被 reasoning 消耗，`delta.content` 为空；token 展示需另行处理 `reasoning_content`。结论回写在 [docs/streaming-design.md](../docs/streaming-design.md) §8。

**测试**：新增 3 条 SSE 测试（四事件 + R5 + 白名单；pending 事件非 409；已有 pending 时不再调用图）；全量 **535 passed**（Day 18 的 532 + 3）。精确路由表加 `/chat/stream`，五项响应与 TraceEvent payload 的既有守卫保持绿色。

**R1（Day 20 已实施）**：当前 8 个工具已越过 `>6` 的触发线（Day 18 起），回喂压缩（两条视图：`_to_tool_messages` 2000 字符截断 + `analysis` 读全量）已在 Day 20 落地，验证见「Day 20」一节。

**S-13（登记，未做）**：SSE 无 `Last-Event-ID` / 断线续传；客户端断线重试会重复 LLM 调用与 run，本轮按裁定明确不做。

### R1 回喂压缩（Day 20）

**实现（方案 C+A，裁定）**：`analysis` 节点继续读**全量** observations（两条视图的另一条，N-6 不回归）；只有回放出口 [app/core/llm.py](../app/core/llm.py) 的 `_to_tool_messages` 做压缩——单条工具结果超过 **2000 字符**（按字符计，不按字节）就截到 2000 并追加尾缀 `\n...[结果被截断，原长度 X 字符]`，不超过则原样。工具无关，覆盖所有 `chat_with_tools()` 调用点；State 的 `tool_inputs.result`、observations、`result_bytes` 可观测性全部不动。

**测试**：先红后改，4 条新测试（超限截断+尾缀带原长 / 边界 2000 与 1999 原样 / 按字符数计非字节 / 同轮一超限一不超时角色-ID-配对不变）；`test_tool_message_reconstruction` 原 14 条形状测试保持绿；全量 **539 passed**（Day 19 的 535 + 4），零真机。

**真机回归（2026-10-27，预算追加后实耗 33 次）**：冒烟「3 号机怎么样」4 次调用通过（health 结果 145 字节不触发截断）；M1 与 Day 18 基线一致 PASS（6 次）；M2 与基线同签名 FAIL（`params_ok=False` 已知边界，非 R1 波及，5 次）；T3 首跑被 `--max-calls 8` 预算闸掐断（`BudgetExceeded`，E-5 口径半条记录=运行 bug，harness 参数问题，非模型错误、非截断引起；T3 结构上需要 8 次调用），cap=9 重跑 **verdict=1、passed、答案含 49.68、`rag_measure_hit=True`**（7 次）——`search_knowledge` 回放（4.5–9KB）被截断后模型仍答对测量差值。嵌入 API 4 次。证据：`evals/results/day20-single-turn-20261027-M1.csv`、`day20-single-turn-20261027-M2.csv`、`day20-cross-turn-20261027-T3.csv`（掐断留档）与 `day20-cross-turn-20261027-T3-rerun.csv`。

### Day 22：Query Rewrite（RAG 检索前的指代消解）

**实现（方案 A + 混合，裁定）**：`search_knowledge` 检索前做指代消解——[app/rag/rewrite.py](../app/rag/rewrite.py) 的 `QueryRewriter` 规则先判（query 含数字设备 ID / `A-\d{3}` 编号 / 五个机型词 → `explicit_device_id`/`explicit_device_type` 跳过，0 次 LLM；无 history → `no_history` 跳过），只有既无设备锚点又有上下文时才调一次模型；失败或空输出 fail-open 用原 query（`llm_failed`）；改写结果 strip + **cap 200 字符**（与 `query` 参数上限一致）。提示词只喂最近 1–2 轮 history。`app/rag` 不 import `app.core`（§12.5 决定四）：改写器构造参数是 `complete(system, user)` 可等待函数，由组合根把 `app.core.llm.chat` 包进去注入。工具返回 dict 新增可观测块 `query_rewrite{original, rewritten, skipped, reason}`——**这是给模型和用户看的，不是审计记录**（审计看 `tool_inputs` / `tool_executed`）。依赖注入链：registry 声明 `rewriter`+`history` → `_resolve_deps` → executor/execute_approved 用 `_history_window(state)` 传 history（直读 `state["history"]` 被收口守卫拒绝）；`build_agent_graph` 与 `app/api/deps.py`、`evals/runner.py` 均已装配（runner 用同一个 `CountingLLM`，改写调用计入 `--max-calls`）。

**测试**：先红后改，12 条新测试（rewrite 单元 9：指代改写 / 显式设备跳过 / 编号与机型词跳过 / 无 history 跳过 / 异常与空输出 fail-open / 200 字符截断 / 只喂最近两轮；工具级 3：`query_rewrite` 进返回且检索用改写后 query / 未装配时 `rewriter_unconfigured` / executor 注入 state history 与图级 rewriter）；全量 **551 passed**（Day 20 的 539 + 12），零真机；runner `--self-check` OK。

**真机验证（2026-10-27，验收账 21 / 25 次 LLM；另 demo 复核 2 次，共 23）**：验收三件套——① T3 **verdict=1、`rag_measure_hit=True`、49.68 答对**（9 次；calls 与基线一致说明模型自带设备锚点、规则跳过按设计生效）；② T1 verdict=1 无回归（8 次，不调检索）；③ **离线对比**（4 条指代 query，raw vs rewritten）：T3 原问句「比正常范围高多少？」**原 query 未进 top-5 → 改写后命中压缩机手册 §2（第 5 位）**，其余 2 条持平、1 条名次 2→3 仍命中。证据：`evals/results/day22-rewrite-offline-20261027.txt`、`day22-cross-turn-20261027-T3.csv`、`day22-cross-turn-20261027-T1.csv`。演示：`python scripts/demo.py`（10 步：健康 / chat / HITL 暂停与确认 / runs / 事件 / 工单 / SSE / Query Rewrite 内部调用 / 跨会话记忆；第 9 步直接调改写器）。

**已知边界（QR-6，非缺陷）**：改写器与 intent 层存在功能重叠。当 intent 已解析出 `device_id` 时，模型给出的 query 自带设备锚点，改写器规则跳过。**这是分层设计的结果**：intent 层做粗粒度消解，改写器做检索前的兜底——不是"唯一防线"，是"第二道兜底"（T3 真机 calls=9 就是这个事实的直接证据）。

**已知缺口（登记，不假装证到）**：`query_rewrite` 字段**未在 T3/T1 端到端日志观测**（跑 T3 时 runner 还没加该打印，且该轮规则跳过未触发改写；字段正确性由单测覆盖，runner `--verbose` 现已支持下次真跑可见）——见已知缺口表 QR-7（QR-6 是设计边界，不入缺口表；QR-1 是延迟代价）。

### Day 23：MCP Server（最小可讲版本）

**目标**：让外部 AI 客户端按 MCP 协议直接发现并调用平台只读能力，同时**不制造第二套业务实现**。

**实现（方案 B，裁定）**：[mcp_server/server.py](../mcp_server/server.py) 手动实现 stdio JSON-RPC 2.0，零新依赖（官方 `mcp` SDK 会带进 `httpx-sse` / `sse-starlette` / `python-multipart` 三个未装依赖，按裁定不引入）。协议版本固定 `2025-06-18`；传输为**按行分隔**的 JSON-RPC（每行一条、行内禁换行）；**stdout 只许协议流**，诊断一律 stderr。支持 `initialize` / `notifications/initialized` / `tools/list` / `tools/call`。`tools/list` 的工具清单与 `inputSchema` 全部由 `app.tools.registry` 生成（**注册表仍是唯一授权来源**），白名单 `EXPOSED_TOOLS` 只放 `get_device_health_summary` 与 `query_work_order`（都只依赖 `session_factory`，MCP 进程用 `app.core.database.async_session` 注入）。错误分两层：协议问题回 JSON-RPC error（`-32700/-32600/-32601/-32602`），工具失败回 `result.isError=true`（参数不合法带字段级原因，执行失败只回异常类型名）。

**测试**：先红后改，10 条 `tests/test_mcp_server.py`（initialize 形状 / tools/list 恰两个且 schema 合法 / 真实查库 content / 未知工具 -32602 / 参数非法 isError / 未知方法与通知无响应 / id 类型原样带回 / **stdout 只有 JSON 行** / AST 守卫：服务端所有 `print` 必须 `file=sys.stderr`）。全量 **561 passed**（551 + 10），零真机 LLM。

**端到端验收（2026-10-27，本地进程，零 LLM）**：`scripts/mcp_client_demo.py` 用 subprocess 拉起 server，完整链路 `initialize`（protocol=2025-06-18）→ `tools/list`（2 个工具）→ `tools/call` 真实查库：`device_id=3, status=fault, 最新温度109.68`（工单查询 `returned=1`）→ 未知工具 `delete_all_devices` 返回 `-32602`。请求/响应原文见 [evals/results/day23-mcp-20261027.log](../evals/results/day23-mcp-20261027.log)。

**边界（明确不做）**：MCP 层是适配器，不是第二道边界——不做鉴权/审计、不暴露 `search_knowledge`（避免外部客户端触发建索引与改写模型调用）、不支持 Streamable HTTP/SSE、不改注册表、不碰 Agent/State。细节见 [mcp_server/README.md](../mcp_server/README.md)。

### Day 24：Docker（最小可讲版本）

**目标**：`docker compose up -d` 一键起「应用 + PostgreSQL」，同时避开 Windows 本地启动的特殊路径。

**实现**：单阶段 [Dockerfile](../Dockerfile)（`python:3.12-slim`；依赖全为纯 wheel，多阶段无收益——`--no-cache-dir` 已省缓存）；[.dockerignore](../.dockerignore) 排除 `.env`/`.git`/`tests`/`evals`/缓存（**`.env` 不进镜像层是安全项**，已用 `docker run ... test -e /app/.env` 验证 `no-env-in-image`）；[entrypoint.sh](../entrypoint.sh)（LF 换行，`set -e` → `alembic upgrade head` → `exec uvicorn app.main:app --host 0.0.0.0`）；`docker-compose.yml` 新增 `app` 服务（`build: .`、`depends_on: postgres: condition: service_healthy`、`POSTGRES_HOST=postgres`、`ZHIPUAI_API_KEY` 从宿主透传、`8000:8000`，未改 postgres 服务）。

**两个启动入口（刻意不同）**：Windows 本地必须 `python scripts/run_server.py`（psycopg3 不支持 Proactor，脚本设 Selector policy + loop factory）；Linux 容器直接 `uvicorn app.main:app`——容器里没有 Proactor 问题，保留 run_server 反而多一层。

**迁移策略（fail-fast）**：`upgrade head` 幂等，“已经跑过”不会失败；真失败只可能是 DB 未就绪或迁移脚本错，让容器退出比“起来了但查表报错”更容易归因。启动日志实测：`[entrypoint] alembic upgrade head` → `Application startup complete`。

**构建网络实测（2026-10-28）**：直连 Docker Hub 首次 `auth.docker.io` 超时 → 单独 `docker pull` 重试成功；pip 直连 `files.pythonhosted.org` 942s 读超时 → 按裁定切清华源一次成功（`docker compose build app --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple`），Dockerfile 内置 `ARG PIP_INDEX_URL` 与 `--timeout 60 --retries 3`。**注意**：`docker compose build | tee` 会吞掉真实退出码（Windows 管道陷阱），本次以 `BUILD_EXIT=$?` 落盘为准。

**验收（证据 [evals/results/day24-docker-20261028.log](../evals/results/day24-docker-20261028.log)）**：镜像 `ai-agent-app:latest` **455MB**（压缩 98MB）；`docker compose up -d` 后 `UP_EXIT=0`、**3 秒 `/health=200`**；容器内 `POST /api/v1/agent/chat` 返回 `200`，`answer` 含「3号机当前状态为故障，最新温度109.68…」（**真机 1 次**）；`docker compose down` 后 `docker compose ps` 表头无行；随后单独恢复 `postgres` 容器供后续开发。全量 **562 passed**（562 = Day 23 的 561 + `test_exposed_tools_all_exist_in_registry`）。

**边界**：不做多阶段构建、不加 Redis/Milvus、不改 `app/` 代码；镜像内含测试依赖（+10MB，接受）；`httpx2` 等依赖由容器内 pip 按 requirements 解析。

### 已知缺口汇总（G-1..G-17 + G-3b + G3-5 + O-1 + O-2 + S-13 + R1 + QR-1..7 + MCP-1..9 + DK-1..12 + M-9 风险）

| 编号 | 描述 | 触发条件 | 当前处置 |
|---|---|---|---|
| G-1 | 无鉴权，`thread_id` 就是会话/批准凭据 | 真实部署前 | 演示可接受，不声称生产安全 |
| G-2 | 无“谁批的/什么时候”持久审计；`operator/comment` 客户端自报 | 审计/合规需求出现 | 不声称 HITL 有审计；审批事件未入可观测性 |
| G-3 | 无会话级锁时，并发 confirm 可能都通过 pending 检查并重复执行；M-9 后 PostgresSaver 让多 worker 共享同一 checkpoint 库，但 409 本身仍不是互斥锁 | 多客户端/多 worker 同时确认同一 thread | **部分闭合（Day 17）**：生产 `AsyncPostgresSaver` 下 confirm/cancel 用事务级 advisory lock（`pg_try_advisory_xact_lock(hashtextextended(thread_id,0))`，SQLAlchemy async session）串行化；抢锁失败 409 `confirmation_in_progress`。chat 路径不锁 → 见 G3-5 |
| G-3b | **持锁请求卡住时锁可能长期持有**：advisory xact lock 覆盖 confirm 的恢复与 LLM 分析全程；若该请求挂起（LLM 慢/客户端断连后任务未取消），锁和一条数据库连接会一直被占用，其他确认持续 409，池上限 5 也可能被耗尽 | LLM 长尾、客户端断连、同一 thread 连续确认、并发确认增多 | 记录，未修（Day 17 按裁定不扩大范围）；当前依赖 LLM 超时（Day 8）兜底，但无锁等待上限/看门狗/池饱和度指标；生产前需补请求超时、连接占用监控与并发压测 |
| G3-5 | **chat 与 confirm 的竞态**：`/chat` 不持会话锁，chat 与 confirm 并发时可能覆盖/交错 pending 状态；同一个 thread 上“先聊再批”的时序仍不由服务端保证 | 多客户端或多 worker 同时对同一 thread 发 chat 与 confirm | 记录，未修（Day 17 按裁定不扩大范围）；多 worker 部署前需把 turn 级串行化统一到 chat/confirm/cancel 三条路径 |
| G-4 | 生产 checkpointer 已由 `AsyncPostgresSaver` 持久化；测试默认仍 `MemorySaver`；真实两进程重启已验证（8 次调用，第二轮非 404） | 多进程/重启恢复 | **M-9 生产持久化已闭合（桩测 4 条 + 真实两进程验证）**；测试默认仍 `MemorySaver`；多 worker 并发仍见 G-3 |
| G-5 | 非 exactly-once；执行后、checkpoint 前崩溃可能重复 | 接真实控制工具前 | 模拟工具无副作用；真实控制需 `approval_id` 幂等 |
| G-6 | 意图级高风险主场景 | 要让“停机 3 号”走 HITL | Day 15 D-3 已闭合 `device_control`（模拟）；`threshold_change` 仍只拦停 |
| G-7 | 评测无法人工批准；高风险 case 会 interrupt | 评测加入高风险调用 | 需自动批准桩；当前不跑高风险 evals |
| G-8 | 无 TTL/清理；checkpoint 写入 `checkpoints/checkpoint_blobs/checkpoint_writes` 后永久保留（旧 `MemorySaver` 同理） | 线程长期不确认 | 记录，Phase 9/10；冒烟清理脚本只清 run/memory，不清 checkpoint |
| G-9 | 404/409 是枚举口；M-9 后 404 通常只表示该 thread 从未写 checkpoint（不再等价于重启丢会话；DB 故障另见 5xx） | 把它当安全边界前 | **已闭合（Day 17，测试/文档层）**：真实 PostgresSaver 的 404/409/500 矩阵已由 4 条 HTTP 测试覆盖（未知 thread 404 且无 checkpoint；无 pending 409；删除后 404；DB 故障 500）。404/409 仍不是鉴权边界（G-1） |
| G-10 | 模拟工具不是真实控制 | 接真实设备时 | clearly labeled mock；不写库、不下发指令 |
| G-11 | 同轮多条 blocked 只批第一条 | 模型一次提多条高风险调用 | 其余不执行、不重试；先拆请求 |
| G-12 | LangGraph 版本耦合（1.2.15 resume/整节点重跑） | 升级 LangGraph 时 | N-9 回归测试会红；升级前重看 |
| G-13 | `user_id` 客户端自报、未鉴权 | 真实用户隔离/安全 | 与 G-1 同类；当前演示可接受 |
| G-14 | 记忆不进高风险审批 | 记忆参与风险判定时 | `long_term_memory` 只作 analysis 上下文，不改变审批 |
| G-15 | 无记忆删除/TTL HTTP 端点 | 用户要求删除/合规 | 只能 DB 手工清；清理脚本仅删指定 ID |
| G-16 | 匿名无长期记忆（no-op） | 匿名用户期望记忆 | 设计决定；不建 anonymous 共享桶 |
| G-17 | 记忆应用层已缓解但非生产级 | 真实用户反馈“记住了但没按我说的做” | Plan C 结构化注入；CS1 `0826` 单样本、依赖模型 |
| O-1 | 可观测性中等版：4 类事件；完整 8 类/审批事件/保留策略/查询鉴权未做 | 需要完整因果链/合规审计 | 4 类已实现；其余未做 |
| O-2 | ~~存储层 404 覆盖缺口~~：此前 `test_api_agent` 的 404 用 fake graph，不经过 PostgresSaver；真实两进程只覆盖“已存在 thread 重启后 200”，未测 checkpoint 表被清空 / DB 不可用 / 未知 thread 在真实存储层的 404 vs 5xx 矩阵 | 客户端或监控依赖 404 区分，或更换 checkpointer/schema 时 | **已闭合（Day 17）**：`test_postgres_checkpointer.py` 新增 4 条真实 PostgresSaver HTTP 用例——未知 thread 404 且 `aget_tuple is None`、正常 200 → 无 pending 409 → `adelete_thread` 后 404、confirm/cancel 未知 404、checkpoint 池关闭 → 500。fake graph 的 404 仍只证明路由层，不再被当作存储层证明 |
| S-13 | **SSE 无断线续传**：没有 `Last-Event-ID` / 事件缓冲，客户端断线重连只能重发请求；可能重复 LLM 调用与 run | 客户端自动重试、网络抖动、长流被代理切断 | 记录，未做（Day 19 按裁定不做）；重连语义与幂等键需单独设计 |
| R1 | **回喂上下文膨胀**：每轮把全部历史工具结果重发给模型 | 8 工具 > 6 阈值（Day 18 起已触发） | **Day 20 已实施**：2000 字符截断（`_to_tool_messages` 单出口 + 尾缀标原长），`analysis` 读全量 observations（两条视图）；T3 真机验证截断生效后仍答对 49.68 |
| QR-1 | **Query Rewrite 的延迟代价**：未跳过的检索多一次 LLM 调用（本机实测 5–15 秒量级） | 需要改写且不可跳过时 | 接受（重智能轻延迟）；规则先判是主要成本控制——自带设备锚点/无 history 的查询零成本 |
| QR-2 | **改写可能解错指代**：错误改写会让检索返回“看起来正常”的块（K-3 同款失败形状） | 模型改写质量下降 / 历史有歧义 | 已缓解：规则跳过 + 提示词只喂最近 1–2 轮 + `query_rewrite` 前后可见；未做二次校验（离线 4/4 方向正确） |
| QR-3 | **T1 无法度量改写改善**：T1 第 2 轮不调检索，改善无从体现 | 想把 T1 当改写收益指标时 | 已处置：T1 只做无回归验收；改善证据改用离线 raw vs rewritten 对比 |
| QR-4 | **改写使检索轮调用数 +1**：未跳过的检索多一次 LLM 调用 | 收紧预算上限时 | 已处置：T3 以 `--max-calls 12` 跑；预算按实际计数，不按“基线 8 次”预估 |
| QR-5 | **history 原话进改写提示词**（注入面） | 用户输入含对抗内容 | 与既有分析/记忆注入面同性质；只喂最近 1–2 轮、结果 cap 200；不新增风险等级 |
| QR-6 | **改写器与 intent 层功能重叠**（**设计边界，非缺陷**）：intent 已解析 device_id 时模型 query 自带锚点，规则跳过 | 误以为“改写没生效”时 | 明确为“第二道兜底”；T3 calls=9 即证据；已写进 README / 面试话术 |
| QR-7 | **Query Rewrite 可观测未在端到端日志验证**：`query_rewrite{original, rewritten, skipped, reason}` 只经单测与离线探针断言，T3/T1 真机日志里没看到（跑 T3 时 runner 尚未打印；且该轮大概率规则跳过） | 需要端到端展示改写前后时 | 登记，不假装证到：runner `--verbose` 已加 `query_rewrite` 打印，下次真跑可见；不改结论（T3 通过、离线对比改善证据成立） |

M-9 另登记十项实施风险（M9-1..M9-10：双驱动 DSN、Windows Proactor、setup/Alembic 双轨、池生命周期、404 语义、checkpoint 表增长、HITL 跨实例并发、序列化/升级、测试双轨、数据安全/运维），详见 [docs/postgres-checkpointer-design.md](../docs/postgres-checkpointer-design.md) §10；其中与既有缺口重叠的是 G-3/G-4/G-5/G-8/G-9/G-12。

### 工程风险登记（MCP / Docker）

Docker 行记为 `DK-*`，避免与 Day 7 审计的 `D-1..D-4`（`errors`/`tool_inputs` 遗留问题）编号冲突。

Day 23/24 Stage 0 风险清单的最终处置；每行都有触发条件与当前处置，**已修项留档是为了说明“坑真实存在且已处理”**，不是待办。

| 编号 | 描述 | 触发条件 | 当前处置 |
|---|---|---|---|
| MCP-1 | stdout 污染破坏 JSON-RPC 流 | 任何 `print` 到 stdout | **已修**：诊断只走 stderr；有“stdout 只有 JSON 行”测试 + AST 打印守卫 |
| MCP-2 | 协议版本只认 `2025-06-18` | 客户端协商其他版本 | 登记：固定版本、文档标注；换版本需重测握手 |
| MCP-3 | 错误形状分层 | 工具失败被误当协议错 | **已实现**：未知方法/工具 → JSON-RPC error（-32601/-32602）；工具失败 → `result.isError=true`；测试覆盖 |
| MCP-4 | JSON-RPC id 类型 | number/string 混用回包 | **已修**：id 原样回带；number/string 各一条测试 |
| MCP-5 | 行分隔/紧凑序列化 | 结果文本含换行破坏帧 | **已修**：`separators=(",",":")` + 单行测试 |
| MCP-6 | 无鉴权/审计 | 暴露到生产 | 明确非目标（适配器不是边界）；生产前单独设计 |
| MCP-7 | Windows 控制台编码 | 中文乱码/协议解析失败 | **已处理**：服务端 `reconfigure(utf-8)`；客户端 `PYTHONIOENCODING=utf-8` |
| MCP-8 | 结果大小（工单最多 50 条） | 大结果返回 | 登记：接受，不分页；描述已截 200 字 |
| MCP-9 | 规范漂移（如 `resultType`） | 升级 MCP 规范 | 登记：版本固定；升级需重测并更新 docs |
| DK-1 | entrypoint CRLF | Windows 检出/构建 | **已修**：文件 LF + Dockerfile `sed` + `.gitattributes` |
| DK-2 | 构建上下文过大 | 本地构建 | **已修**：`.dockerignore` 排除 `.git`/`.venv`/缓存/测试/评测 |
| DK-3 | `.env` 进镜像层 | 构建时 `COPY . .` | **已修**：`.dockerignore` 排除；实测镜像内 `no-env-in-image` |
| DK-4 | 迁移未跑（全新卷查表报错） | 首次启动/新卷 | **已修**：entrypoint `alembic upgrade head`，fail-fast |
| DK-5 | app 比 PG 先就绪 | `compose up` 启动竞态 | **已修**：`depends_on: postgres: condition: service_healthy` |
| DK-6 | lifespan 强依赖 DB | PG 不可用 | 设计使然：启动失败即暴露；无静默退回内存 |
| DK-7 | 缺 `ZHIPUAI_API_KEY` | 宿主未设置 | 登记：compose 透传；缺失时请求期 `get_llm` fail-closed |
| DK-8 | 镜像含测试依赖（+10MB） | 构建镜像 | 接受（不为此拆 requirements） |
| DK-9 | compose `version:` 键已废弃 | 老式编辑 | 不添加 |
| DK-10 | 容器编码/时区 | 中文输出 | **已处理**：`PYTHONIOENCODING=utf-8`、`LANG=C.UTF-8` |
| DK-11 | 宿主 5432 被占 | 本地已有 PG | 不影响：容器内走服务名 `postgres:5432` |
| DK-12 | 构建需要外网 | 断网/镜像源不可达 | 登记：`ARG PIP_INDEX_URL` 可切源；两条都不通即停（不偷偷重试） |

### 冒烟后清理（下次冒烟前）

真机冒烟会写开发库的 `agent_runs` / `agent_events` 与 `user_memory`。下次冒烟前先清理上次的显式 ID：

```bash
PYTHONPATH=. python scripts/clean_smoke_data.py \
  --thread-id <smoke-thread-1> --thread-id <smoke-thread-2> \
  --user-id <smoke-user>
```

脚本只删显式传入的 ID：先按 `run_id` 删 `agent_events`，再删 `agent_runs`，最后按 `user_id` 删 `user_memory`。Day 15 的 smoke 已清掉 **6 runs / 15 events / `eval-user-cs1` 1 行**。**M-9 后 checkpoint 行不在这个脚本的清理范围内**：需要时用 `AsyncPostgresSaver.adelete_thread(thread_id)` 或按显式 `thread_id` 手工清 `checkpoints/checkpoint_blobs/checkpoint_writes`。

### 开发约定（两条，人与 AI 都守）

- **范围外修正必须单列。** 干活时顺手改了授权清单之外的东西（典型场景：同步 README 时发现更早的过期行），报告里逐条给**文件名 + 现行行号 + 为什么过期**，不合并成"顺带修了几处"。
- **amend 的自曝写进 message 本身。** 未推送的 commit 修 message 时，新 message 里必须有一句"原 message 哪里不准、为什么改"；只写在对话里不算——git history 的读者看不见对话。

### 测试

开发数据库为 `smartops`，测试数据库为 `smartops_test`。测试夹具在运行时会依次：

1. 执行安全护栏 `assert_safe_test_database()`：校验测试库名是合法 PostgreSQL 标识符、包含 `test`、且与开发库名不同；若测试库与开发库同名或无法确认，直接报错拒绝运行；
2. 通过护栏后调用 `scripts/ensure_test_db.py` 幂等创建测试库（已存在则跳过，永不删除、不重建）；
3. 建表、播种、清理等操作只作用于 `smartops_test`，不触碰开发库 `smartops`。

运行测试：

```bash
python -m pytest -v
```

最近一次**全绿**全量运行（2026-10-28，PostgreSQL 可用）：**562 passed, 0 failed, 0 skipped**。其中 Day 14 相关 48 条；Day 15 新增/更新了 `test_trace_store` 4、`test_trace_emit` 6、`test_api_observability` 15、`test_observability_integration` 2，`test_hitl` 36→40；M-9 新增 `test_postgres_checkpointer` 4 条（历史跨实例恢复 / HITL pending 跨实例 / lifespan 安装与恢复 holder / Windows Proactor 守卫）；**Day 17 新增 `test_thread_lock` 3 条（真实 PostgresSaver + 并发 confirm 一胜一 409 / 同库断言正反例）+ `test_postgres_checkpointer` 再增 4 条 G-9 矩阵（未知 thread 404 且无 checkpoint / 正控制与删除后 404 / confirm+cancel 未知 404 / DB 故障 500）；Day 18 新增 `test_work_order_tools` 8 条；Day 19 新增 `test_api_agent_stream` 3 条（四事件+R5+白名单 / pending 事件非 409 / 已有 pending 不再调用图）；Day 20 新增 `test_tool_message_reconstruction` 4 条 R1 压缩测试（超限截断+尾缀 / 按字符计 / 配对不变 / 边界原样）；Day 22 新增 `test_query_rewrite` 9 条（指代改写 / 三类跳过 / 两种 fail-open / 200 截断 / 只喂最近两轮）与 `test_knowledge_tools` 3 条（query_rewrite 进返回且检索用改写后 query / rewriter_unconfigured / executor 注入 history 与 rewriter）；Day 23 新增 `test_mcp_server` 10 条（协议形状 / 双层错误 / stdout 纯净 / AST 打印守卫）**，其余为既有回归。**70+ 既有用例继续用 `MemorySaver`，不连 checkpoint 库**；`test_postgres_checkpointer` 现为 8 条专项测试（4 条 M-9 + 4 条 G-9），需要 PostgreSQL（Proactor 守卫除外）；`test_thread_lock` 的并发用例需要 PostgreSQL。（Day 12 时各文件实测：业务/API 基线 99、Day 4 地基 20、Day 5/7 图 46、Day 6/7/8 Tool Calling 46、Day 7 消息重建 14、Day 8 State 契约与漂移守卫 34、Day 8 超时 6、Day 9 跨轮记忆 8、Day 10 跨轮隔离 2、Day 10 意图提示词守卫 3、Day 11 API 端点 19、**Day 12 RAG 95**；该结果已实际验证，仅代表本次运行。）

> **口径说明**：各 Day 小节与历史记录里的 `N passed` 均为**当时值**（保留作演进记录，不改成当前值）；当前基线只以 [docs/number-lockdown.md](../docs/number-lockdown.md) 为准（当前 562）。

环境受限阶段（PostgreSQL 未启动）的过程记录：改前 259 passed / 133 errors → 改后 295 passed / 133 errors；133 个 error 全部是 `test_engine` fixture 连不上本地 PG，不是断言失败。恢复 PG 后 133 个 DB 用例全部通过；Day 13 最终 432 全绿，Day 14 方案 A 时 475 全绿，方案 C 后 481 全绿，Day 15 后 513 全绿，**M-9 后 517 全绿、Day 17 后 524、Day 18 后 532、Day 19 后 535、Day 20 后 539、Day 22 后 551、Day 23 后 561、Day 24 后 562 全绿**。**Day 13 四条核心断言单列**：`test_turn_start_resets_per_turn_fields_and_keeps_accumulated_ones`（approval 重置）、`test_executor_entry_matches_declared_contract`（`_execute_tool_call` 六键形状）、`test_new_session_returns_thread_id_and_ok_answer`（响应精确五项）、`test_route_table_is_exactly_as_declared`（11 条 OpenAPI 路由逐条）。Day 14 另加：`test_turn_start_resets_...` 的 `user_id` 不重置断言、`test_high_risk_intents_...` 的 7 工具精确集、`test_registry_generates_openai_tool_schemas` 对 `recall_preference` 全可选参数的显式例外，以及合并级 `test_graph_injects_state_user_id_into_memory_tool`。

`evals/`（真机评测）**不在 pytest 计数里**：`runner.py` 不匹配 `test_*.py`，pytest 根本不收集它——该计数在加入 `evals/` 前后完全一致，这条本身就是"评测默认不进 pytest"落实了的证据。要跑评测得显式 `python -m evals.runner`，并且它花的钱不可复现。**Day 13 新增高风险模拟工具、Day 14 又新增两个记忆 Tool，按 R8 旧 CSVs 不能再直接当基线。** Day 14 的跨会话 CS1 已加入 `cases.yaml`，真实运行会写 `user_memory`，必须显式 `--allow-db-writes` 并清理/更换运行级 user。CSV 现在 **34 列**（新增 `cross_session_verdict/cross_session_detail`）；主 agent 独立 `--self-check` exit 0，`--audit-columns` 通过。CS1 对照：方案 A 及之前（glm-4.6v 三次 + glm-5.3 一次）**均未闭环**；**方案 C（结构化注入）`0826` 一次通过**——`glm-4.6v`、`form_gate=0`、`verdict=1`、`long_term_memory count=1`、答案关键词/顺序/cue 全真、9 次调用。结论是 **G-17 已缓解（仍为单样本、非生产级）**；失败与成功基线 CSV 见 `evals/results/baseline-2026102*.csv`，未 push。

夹具分两种会话语义，写新测试前先确认自己需要哪一种：

- `db_session` —— Service / Repository 层测试用。只 `flush` 不 `commit`，会话关闭时自动回滚，零残留；
- `api_client` + `api_db` —— HTTP 层测试用。API 请求走 `dependency_overrides` 出来的**独立连接**，未提交的数据对它不可见，所以 `tests/_seed.py` 的 helper 必须 `commit`；`api_client` 在用例前后各清一次表，避免残留影响 `total` 断言，也避免污染 `test_init_data.py`（`init_data` 的告警/工单播种是"见任意已存在行即整体跳过"的粗粒度幂等）。

### 项目结构

```
app/
├── main.py              # FastAPI 应用工厂：装配路由、异常处理器与 M-9 lifespan（PostgresSaver 装配/关闭）
├── api/
│   ├── health.py        # /health 路由
│   ├── deps.py          # get_db 注入、page/page_size → skip/limit 转换、history limit 校验、Agent 图组合根（checkpointer holder 默认 MemorySaver + 懒构图 + observability_factory + M-9 set/reset）
│   ├── error_handlers.py# NotFoundError → 404、LLMConfigError → 503、未预期异常 → 500 固定文案
│   └── routes/
│       ├── __init__.py  # /api/v1 聚合路由
│       ├── devices.py   # 4 个设备查询端点（薄，只调 Service）
│       ├── agent.py     # POST /agent/chat + /confirm + /cancel + Day 19 /agent/chat/stream：user_id 归属 / pending 检查 / 本轮 errors 切片 / resume 组装 / run 记录 / SSE 白名单映射（薄，业务判定在图与 Service）；Day 17 confirm/cancel 的 advisory xact lock
│       └── runs.py      # Day 15：GET /agent/threads/{thread_id}/runs + GET /agent/runs/{run_id}（只读查询）
├── agent/
│   ├── state.py         # AgentState（TypedDict）+ new_agent_state + this_turn/turn_start_index；Day 14 加会话级 user_id + long_term_memory（16 字段）
│   ├── prompts.py       # INTENT_/TOOL_/ANALYSIS_/PROPOSE_CONTROL_ 四个专用提示词（Day 14 记忆规则 + Day 15 D-3 提案提示词）
│   ├── nodes.py         # 11 个节点工厂 + 6 个路由函数；turn_start 自动召回；D-3 propose_control；HITL gate；executor/execute_approved 共用 _execute_tool_call；trace 打点
│   └── graph.py         # build_agent_graph()：StateGraph 装配与条件边；D-3 HITL 路由；trace/observability_factory 注入；hitl=None 自动；resume_agent()
├── tools/
│   ├── device_tools.py  # 3 个只读设备 Tool：只调 Service、返回 dict、session_factory 必填
│   ├── knowledge_tools.py # 第 4 个只读 Tool（Day 12 1C）：检索 app/rag，机型经 device_service 查库得到
│   ├── control_tools.py # 第 5 个工具（Day 13）：明确标注的模拟控制工具，risk=high、只读设备档案、不操作真实设备
│   ├── memory_tools.py  # Day 14：remember_preference / recall_preference；只存用户原话，key 服务端生成；params 无 user_id，身份由 deps 注入；匿名 no-op
│   ├── work_order_tools.py # 第 8 个 Tool（Day 18）：query_work_order 按设备查工单明细；只读、设备必填、失败 fail-closed
│   └── registry.py      # ToolSpec + TOOL_SPECS + TOOL_SCHEMAS：8 个工具；授权、风险与依赖声明的唯一来源
├── rag/                 # Day 12：RAG 独立模块（AGENTS.md §4 第 7 条）——不 import app.core/services/agent/tools
│   ├── types.py         # Chunk 七字段值对象（KNOWLEDGE_DIR 也在这里，与 .gitignore 白名单同一处约定）
│   ├── chunker.py       # A 案按 ## 切块 + front matter 解析（缺 synthetic 硬失败）+ token 估算与超限报警
│   ├── embedding.py     # Embedder 抽象 + StubEmbedder（零网络）+ ZhipuEmbedder（embedding-3, 1024 维，fail-closed）
│   ├── retriever.py     # Retriever 可替换接口 + InMemoryRetriever（余弦 + 过滤下推；未知过滤键直接 raise）
│   └── rewrite.py       # Day 22：Query Rewrite（规则先判跳过 / 注入 complete() 调模型 / fail-open / cap 200 字符）
├── core/
│   ├── config.py        # Pydantic Settings（读取 .env）；M-9 加 psycopg3 的 postgres_conninfo / test_postgres_conninfo
│   ├── checkpointer.py  # Day 16 M-9：AsyncConnectionPool + AsyncPostgresSaver + setup()；Windows Proactor 守卫；Day 17 同库断言（database_url 与 postgres_conninfo 的 host/port/db）
│   ├── llm.py           # get_llm()：唯一客户端初始化点；ChatResult/chat_meta + ToolCallResult 的 token/finish_reason
│   ├── database.py      # SQLAlchemy 异步引擎配置
│   ├── enums.py         # DeviceStatus / AlarmSeverity / WorkOrderStatus / Priority
│   └── exceptions.py    # 领域异常 NotFoundError / DeviceNotFoundError
├── observability/       # Day 15：纯内存事件契约（不 import DB/框架）
│   ├── trace_store.py   # TraceEvent / TraceStore / NoopTrace / InMemoryTrace / current_trace / use_trace
│   └── assistant_content.py # Day 19 R5：按请求的 assistant_content 旁路（ContextVar；默认 Noop；不进 State / 不改 TraceEvent）
├── models/
│   ├── __init__.py
│   ├── device.py        # 设备模型
│   ├── device_history.py # 设备历史数据模型
│   ├── alarm.py         # 报警模型
│   ├── work_order.py    # 工单模型
│   ├── user_memory.py   # Day 14：用户偏好表 UserMemory（JSONB 存原话字符串 + 唯一 user_id/memory_key）
│   └── agent_run.py     # Day 15：AgentRun / AgentEvent 两张可观测性表
├── schemas/
│   ├── __init__.py
│   ├── device.py        # 设备请求/响应 Schema（含 DeviceListResponse、DeviceHealthSummary）
│   ├── agent.py         # AgentChatRequest（含 user_id）/ AgentChatResponse（含 pending_confirmation）+ AgentConfirmRequest / AgentCancelRequest
│   ├── run.py           # Day 15：run 列表/详情 + 事件响应 Schema
│   ├── alarm.py         # 报警 Schema
│   └── work_order.py    # 工单 Schema
├── repositories/
│   ├── __init__.py
│   ├── device_repo.py   # 设备数据访问（分页含 ORDER BY Device.id）
│   ├── device_history_repo.py
│   ├── alarm_repo.py    # 含 count_alarms_since
│   ├── work_order_repo.py # 含 count_active_by_device；Day 18 加 query_work_orders（可选 status / 排除 completed）
│   ├── user_memory_repo.py # Day 14：upsert/get/list；不 commit
│   └── agent_run_repo.py # Day 15：run/event 写入与查询；不 commit
└── services/
    ├── __init__.py
    ├── device_service.py # 设备业务逻辑（唯一业务入口，含 get_device_health_summary）
    ├── alarm_service.py
    ├── work_order_service.py # 含 query_work_orders（Day 18：unfinished 口径 + limit+1 探测）
    ├── memory_service.py # Day 14：偏好读写；事务边界在 Service
    └── observability_service.py # Day 15：run/event 落库与查询；事务边界在 Service

alembic/
├── env.py               # Alembic 配置
├── script.py.mako
└── versions/            # initial_schema → 枚举 CHECK 约束/server_default → 复合索引 6de0ed8a7bba
                         # → Day 14 user_memory：c7a4e2f91b03
                         # → Day 15 agent_runs/agent_events：d8b1f3a72c40
                         # （M-9 checkpoint 四表不在这里，由 AsyncPostgresSaver.setup() 管理）

mcp_server/                      # Day 23：MCP stdio 适配器（手动 JSON-RPC，零新依赖；协议 2025-06-18）
├── server.py            # initialize / tools/list / tools/call；白名单只暴露两个只读工具；stdout 纯协议流
└── README.md            # 协议版本、支持方法、两层错误形状、为什么不装 SDK

scripts/
├── init_data.py         # 模拟数据初始化
├── mcp_client_demo.py   # Day 23：最小 MCP client（subprocess 拉起 server，跑完落证据日志）
├── demo.py              # Day 21：10 步一键演示（chat+HITL / runs+事件 / 工单 / SSE / 改写 / 跨会话记忆）
├── run_server.py        # Day 16 M-9：Windows 设 policy + 自定义 uvicorn Selector loop factory（生产入口）
├── ensure_test_db.py    # 幂等创建测试库（配合安全护栏）
└── clean_smoke_data.py  # 按显式 thread_id/user_id 清理冒烟 run/event/记忆行（不含 checkpoint）

tests/
├── conftest.py          # pytest 夹具（安全护栏 + 测试库供给 + api_client）
├── _db_guard.py         # 测试数据库安全护栏
├── _seed.py             # HTTP 层测试的提交型播种 helper
├── test_db_guard.py     # 安全护栏测试
├── test_health.py       # health API 测试
├── test_models.py       # 模型测试
├── test_repositories.py # 仓库层测试
├── test_services.py     # 服务层测试
├── test_schema_validation.py     # 枚举与 Schema 输入校验
├── test_transaction_boundary.py  # 多仓写事务原子回滚
├── test_init_data.py    # 初始化与幂等性测试
├── test_api_devices.py  # 设备查询 API（HTTP 层，23 例）
├── test_device_health_summary.py # 健康摘要业务语义（Service 层，14 例）
├── test_agent_foundation.py      # Agent 地基：状态契约 / Tool 分层 / LLM 配置（20 例；层守卫自 1C 起扫 app/tools/ 全部模块）
├── _llm_stub.py                # 桩 LLM 客户端：可演 text / tool_calls，零网络
├── test_agent_graph.py           # LangGraph 图：条件路由 / 风险闸门 / 失败处理 / 每轮头尾（46 例）
├── test_tool_calling.py          # Day 6/7/8：注册表授权 / 参数校验 / 回环上限 / get_llm 时间上界（46 例）
├── test_tool_message_reconstruction.py # Day 7：消息重建形状与配对不变式（14 例 + Day 20 R1 压缩 4 例）
├── test_query_rewrite.py         # Day 22：Query Rewrite 规则跳过 / fail-open / 200 截断 / 最近两轮（9 例）
├── test_mcp_server.py            # Day 23：MCP 分发协议形状 / 双层错误 / stdout 纯净 / AST 打印守卫（10 例）
├── test_state_contract.py        # Day 8/9：键契约 + 结构守卫（切片收口 / 单一写入方 / reducer 白名单）；Day 15 加 propose_control 第三写入方覆盖
├── test_memory_turns.py          # Day 9：跨轮记忆——提示词取证 / 边界切片 / 恰好 2 条 / 失败入册（8 例）
├── test_cross_turn_isolation.py  # Day 10：跨轮 case 隔离（构造级）+ 共享 saver 污染反例（2 例）
├── test_intent_prompt_cross_turn.py # Day 10：跨轮提示词守卫——输入形态 / 四情形 / 反携带（3 例）
├── test_api_agent.py             # Day 11：聊天端点 HTTP 层 + Day 12 1C：检索装配守卫与出处可证（19 例）
├── test_api_agent_stream.py      # Day 19：/chat/stream 四事件 / answer 五项 / R5 assistant_content / 白名单 / pending 事件（3 例）
├── test_rag_chunker.py           # Day 12：A 案切块边界 / 元数据 / 估算口径 / 超限报警 / 48 块回归锁（26 例）
├── test_rag_embedding.py         # Day 12：桩与真嵌入客户端的装配契约（维度、分批、fail-closed、不回显 Key）（15 例）
├── test_rag_retriever.py         # Day 12：余弦排序 / 过滤下推 / 未知键拒绝 / app.rag 依赖方向守卫（24 例）
├── test_qa_expectations.py       # Day 12：问答对契约与语料一致性（AGENTS.md §6 的"返回结构化结果"落到可核对）（11 例）
├── test_knowledge_tools.py       # Day 12 1C：search_knowledge 参数契约 / 过滤来源 / fail-closed / provider 注入时机（19 例）
├── test_hitl.py                  # Day 13：N-9 语义 / 模拟工具 / 未确认-批准-拒绝-取消 / 自动构图 / AST / HTTP / Day 15 D-3（40 例，DB-free）
├── test_memory_service.py        # Day 14：user_memory upsert / 唯一约束 / 用户隔离 / 事务回滚（8 例）
├── test_memory_tools.py          # Day 14：两个偏好 Tool 的 params/deps/risk / 匿名 no-op / 图→deps→DB 合并级 / 自动召回注入（24 例）
├── test_api_user_id.py           # Day 14：新会话写入 / 续会话继承 / 显式相同 / 显式不同 409（16 例，DB-free）
├── test_trace_store.py           # Day 15：TraceEvent/TraceStore/ContextVar 单元测试（4 例）
├── test_trace_emit.py            # Day 15：节点打点与 ChatResult/token None（6 例）
├── test_api_observability.py     # Day 15：run 列表/详情/边界/fail-open/HITL两段（15 例）
├── test_observability_integration.py # Day 15：D-3 + 可观测性合并级 HTTP 验收（2 例）
├── test_postgres_checkpointer.py # Day 16 M-9 + Day 17 G-9：跨实例 history / HITL pending / lifespan 装配 / Proactor 守卫 + 真实存储层 404/409/500 矩阵（8 例，需要 PostgreSQL）
├── test_thread_lock.py           # Day 17 G-3：真实 PostgresSaver + 并发 confirm 一胜一 409 confirmation_in_progress / 同库断言正反例（3 例，并发用例需要 PostgreSQL）
├── test_work_order_tools.py      # Day 18：query_work_order 参数契约 / 注册表风险与依赖 / 只读意图 / 过滤与设备隔离 / has_more / 截断 / fail-closed（8 例）
├── test_llm_timeout.py           # Day 8：本地慢服务器证超时与重试次数（6 例）
└── test_error_handlers.py        # 异常翻译与凭据不泄露（7 例）

data/knowledge/                   # RAG 语料（.gitignore 里按精确白名单入库，data/* 其余全忽略）
├── 8 份合成文档                    # 4 份机型手册 + 告警码手册 + 故障诊断决策树 + 2 份 SOP；全部带 front matter
├── qa-pairs.yaml                 # 59 条问答对（question / expected_source / expected_answer），层 1 的断言集
└── *.md                          # 全库机型取值 = compressor / motor / pump / valve / sensor（阈值跨机型逐字一致，见设计 §13.1）

docs/                             # 设计文档（各份的"设计 / 实测回写"状态以文件头部标注为准）
├── observability-design.md       # Day 8 Step 3 设计原文 + Day 15 中等事件模型实现回写（§10）
├── streaming-design.md           # Day 8 Step 5：节点流 vs token 流 / R5 决策 / AsyncOpenAI A-B / R1 缓解
├── memory-design.md              # Day 9 Step 3：载体三案 / history + turn_boundaries / 回合边界 / 已知约束
├── cross-turn-eval-design.md     # Day 10：两层判定（形态闸门→记忆信号）/ 六题选项 / 四种结果指向
│                                 # §7 Step 2/3 实测与回归 · §8 发现（T3→RAG 验收目标 / T2 零区分度）
├── http-endpoint-design.md       # Day 11：端点与请求响应契约 / 组合根装配 / thread 语义与并发约束
│                                 # Q6 裁定 B（answer_status 与 history_status 改名区分）；Step 2 已按清单落地
├── rag-design.md                 # Day 12：语料与问答对 / A 案切块 / 嵌入与检索接口 / 层 1 评测与两口径 / §12 十一轮裁定 / §14 1C 设计与冒烟
├── hitl-design.md                # Day 13：N-9 证伪 / 模拟工具契约 / payload / resume / 状态机 / HTTP / answer_status / N-7 三案 / 裁定与实现记录
├── postgres-checkpointer-design.md # Day 16 M-9：方案 A / setup 与 Alembic 双轨 / lifespan 池 / 404 语义 / 桩测 / M9-1..M9-10 风险 / 真机预算
├── interview-notes.md            # Day 16 起草、Day 21 增至 10 段（每段 ≥2 个追问预案；§10 项目不足）
├── number-lockdown.md            # Day 21：数字锁定表（15 行，每行带可执行验证命令）
└── longterm-memory-design.md     # Day 14：user_id 数据流 / user_memory 契约 / 两个偏好 Tool / 方案 C 自动召回与结构化注入 / 跨会话评测 / 已知缺口
                                  # 各设计文档之间按小节互相引用，改编号必须同步改其余文档

evals/                            # 真机评测：**默认不进 pytest**，跑一次要花几十次模型调用
├── cases.yaml                    # 25 条：baseline 10 + gate_probe 6 + 属性探针 4 + 跨轮 T1–T4 + Day 14 CS1
│                                 # T3 自 1C 起带 expect.rag；CS1 是两 thread + 同 user_id 的跨会话偏好 case
├── runner.py                     # 判定 + 34 列 CSV（每列有 COLUMN_CONSUMERS 读者）+ --max-calls 硬预算 + embedding 单独记账
│                                 # 跨轮/跨会话机制：每 case 新构图 / 两层判定 / 预算整条预留 / 零区分度排除
│                                 # + --self-check（15 正例 / 10 反例 / 跨轮 7 / rag 7 / 跨会话 11 / 列审计 / 通过率口径）+ --audit-columns
│                                 # Day 14 加 --allow-db-writes：跨会话真实运行会写 user_memory，默认 NOT_RUN
│                                 # 按 R8 工具集变了，旧 CSV 不能直接当基线，需全量重跑（本批未授权）
├── rag_retrieval.py              # Day 12 层 1：检索质量评测（块级 = KPI / 节级 = 参考指标），--stub 零网络、--limit、两个过滤 arm
└── results/                      # Day 8 四份（baseline/gate-probe/prompt-impact/i2-fix）+ Day 10 八份
                                  # （跨轮两轮：cross-turn-20261016 + step3-*.csv 7 份）+ Day 12 层 1 五份 rag-layer1-*
                                  # + Day 12 1C 端到端一份 baseline-20261021-0127.csv（只有 T3，1 行）
                                  # + Day 14 CS1 七份：baseline-20261023-0300 / 0404 / 0735 / 0739 / 0743 / 0756 / 0826
                                  # + Day 15 真机冒烟：day15-smoke-20261024.json（10 次调用，D-3 + runs/events）
                                  # + Day 16 M-9 两进程重启：m9-restart-20261025.json（8 次调用，PID 5760/24544）
                                  # + Day 17 G-3 并发确认：day17-g3-concurrency-20261025.json（3 次调用，一 200 一 409，PID 14536）
                                  # 各份列不完全一致（早期文件没有 Day 10 的 6 列，更没有 1C 的 6 列 rag_* 与 Day 14 的 2 列跨会话），别直接拼接

requirements.txt         # 新增 langgraph-checkpoint-postgres / psycopg[binary] / psycopg-pool（M-9 单列）
docker-compose.yml       # PostgreSQL + app 服务（Day 24；depends_on healthy / POSTGRES_HOST=postgres）
Dockerfile               # Day 24：单阶段 python:3.12-slim（ARG PIP_INDEX_URL 可切源；镜像 455MB）
.dockerignore            # Day 24：排除 .env / .git / tests / evals / 缓存（安全项）
entrypoint.sh            # Day 24：LF；set -e → alembic upgrade head → exec uvicorn（fail-fast）
alembic.ini              # Alembic 配置
pytest.ini               # asyncio_mode=auto，夹具/测试事件循环 scope=session
```
