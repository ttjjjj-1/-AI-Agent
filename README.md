# -AI-Agent
An enterprise-grade AI Agent for intelligent device operations and maintenance, featuring RAG knowledge retrieval, Tool Calling, fault diagnosis, work-order automation, device control, memory, and observability.
基于 LangGraph 构建面向智能设备运维场景的企业级 AI Agent，通过 RAG、Tool Calling、Memory 和 Human-in-the-loop 实现设备查询、故障诊断、SOP 检索、工单管理、运维报告及高风险设备控制，并结合 PostgreSQL、Redis、Milvus 和 Prometheus/Grafana 构建完整的数据与可观测性体系。

> **⚠️ 上面和下面那张图是目标蓝图，范围大于当前实现。**
> 截至 Day 5，仓库里真正跑得起来的是：FastAPI 应用工厂与 `/health`、4 个只读设备查询端点、PostgreSQL + SQLAlchemy 2.0 异步数据层、Alembic 迁移与复合索引、模拟数据脚本，以及 **LangGraph Agent 图**（意图识别 → 任务规划 → 风险检查 → 工具执行 → 结果分析，带条件路由与高风险闸门）。
> **尚未实现**：RAG、Milvus、Redis Memory、高风险操作的执行与人工确认闭环、Prometheus/Grafana。图中的 `Tool[6 个工具函数]` 目前有 **2 个只读工具**（健康摘要、按编号定位设备）；LLM 自主选工具与填参已在 Day 6 接入，但工具集仍是只读的。
> 请按"规划中"阅读该图，实现进度以下方「快速开始」「Agent 地基」「Agent 图」三节为准。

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
        Tool[6 个工具函数<br/>设备查询 / 报警查询 / 工单生成<br/>设备控制 / 日报生成 / 文档检索]
        Biz[Business Services<br/>Device / Alarm / WorkOrder<br/>Report / Control]
        PG[(PostgreSQL<br/>业务数据)]
        Tool --> Biz
        Biz --> PG
    end

    subgraph Memory_Cap[Memory]
        ShortMem[短期记忆<br/>LangGraph State<br/>MemorySaver / Redis]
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

## 快速开始（Day 1-6：项目基础设施 + 数据库层 + 设备查询 API + Agent 地基 + LangGraph 图 + Tool Calling）

### 环境要求

- Python 3.12+（conda 环境：`agentops`）
- Docker Desktop（用于 PostgreSQL）
- Git
- `.env` 对数据库层是可选项：`app/core/config.py` 的默认值即可连上本地 `docker-compose` 起的 PostgreSQL。要用 LLM 则必须提供 `ZHIPUAI_API_KEY`，写在 `.env` 或环境变量里都行——**但环境变量优先级更高，同名时 `.env` 会被覆盖**（见下方「配置」）。

> 当前阶段已完成：FastAPI 基础项目、PostgreSQL + SQLAlchemy 2.0 异步数据库层、Alembic 迁移、4 个核心 Model、枚举与 Schema 校验、Repository/Service 层、模拟数据生成，**4 个只读设备查询 API 端点**（详情 / 分页列表 / 历史数据 / 健康摘要），`device_histories` 的复合索引迁移（Day 3.5），**Agent 地基**（Day 4：`AgentState` 状态契约 + 1 个只读 Tool + 集中式 LLM 初始化封装），以及 **LangGraph Agent 图**（Day 5：6 个节点 + 4 条条件路由 + 高风险闸门）+ **Tool Calling**（Day 6：模型选工具、注册表授权、参数校验、有界回环）。
> 分层为 `API → Agent → Tool → Service → Repository → Database`。图的入口是 `app.agent.graph.build_agent_graph(llm=..., session_factory=...)`，**目前没有任何 HTTP 端点暴露它**（刻意不为了展示效果硬接聊天接口）。`device_service.get_device_health_summary()` 按"参数简单、返回结构稳定、不返回 ORM"设计，已被 `app/tools/device_tools.py` 包装成 Agent 可用的 Tool。

### 安装

```bash
conda activate agentops
pip install -r requirements.txt
```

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
| `LLM_MODEL` | `glm-4-plus` | LLM 模型名；由 `build_agent_graph()` 消费（调用处可用 `model=` 覆盖） |
| `ZHIPUAI_API_KEY` | *（无默认值 = 未配置）* | 智谱 API Key，`SecretStr` 类型；缺失或空串时 `get_llm()` 抛 `LLMConfigError` |
| `ZHIPUAI_API_BASE` | `https://open.bigmodel.cn/api/paas/v4` | OpenAI-compatible 端点 |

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

除这一条之外，`alembic check` 不报任何其他差异，说明存量迁移链与 `Base.metadata` 是对齐的。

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

```bash
uvicorn app.main:app --reload
```

### API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，返回 `{"status": "ok", "app_name": ..., "version": ...}` |
| GET | `/api/v1/devices` | 设备分页列表 |
| GET | `/api/v1/devices/{device_id}` | 设备详情 |
| GET | `/api/v1/devices/{device_id}/history` | 设备历史数据（按 `timestamp` 倒序） |
| GET | `/api/v1/devices/{device_id}/health-summary` | 设备健康摘要 |
| GET | `/docs` | Swagger UI（FastAPI 内置） |

参数与返回契约：

| 端点 | 入参 | 返回 |
|---|---|---|
| `/api/v1/devices` | `page`（≥1，默认 1）、`page_size`（1–100，默认 20）、`status`（可选，`normal`/`warning`/`fault`） | `{items, total, page, page_size}`；`items` 按 `Device.id` 升序，保证翻页不重不漏 |
| `/api/v1/devices/{id}` | `device_id`（路径，≥1） | `id, device_code, name, type, location, status, created_at, updated_at` |
| `/api/v1/devices/{id}/history` | `device_id`（≥1）、`limit`（1–500，默认 100） | `[{timestamp, temperature, pressure, status}]`，最近 N 条 |
| `/api/v1/devices/{id}/health-summary` | `device_id`（≥1） | `device_id, status, latest_temperature, latest_pressure, recent_alarm_count, active_work_order_count` |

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

**这一节只做地基，没有做 Agent。** `app/agent/` 里目前**没有 LangGraph 图、没有节点、没有条件路由**，也**没有任何对外的聊天端点**——`/docs` 里看不到新接口。落地的四件东西都可以被独立测试：

| 文件 | 作用 | 关键约束 |
|---|---|---|
| `app/agent/state.py` | `AgentState`（`TypedDict`）+ `new_agent_state()` | 只依赖标准库 `typing`，不绑任何框架类型；`plan` / `tool_calls` / `observations` 每次新建，避免多次运行共享同一个可变 list |
| `app/agent/prompts.py` | `SYSTEM_PROMPT` | 职责与限制集中一处，节点内不拼接长文本 |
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
START            → intent
intent     → { planner | analysis }        # 意图未识别 → 直接 analysis 澄清
planner    → { risk_check | analysis }     # plan 为空 → 不执行
risk_check → { executor | confirm_gate }    # risk_level=high → 闸门，不进 executor
executor         → analysis
confirm_gate     → analysis
analysis         → END
```

| 节点 | 用 LLM | 依据 | 写入 |
|---|---|---|---|
| `intent` | ✅ | 模型输出必须是白名单内的意图 + 数字 `device_id` | `intent`, `device_id`, `errors` |
| `planner` | ❌ 规则查表 | 意图 → 步骤名；参数缺失则空 `plan` | `plan`, `errors` |
| `risk_check` | ❌ | 只读意图 → `low`；`device_control` / `threshold_change` → `high` | `risk_level` |
| `executor` | ❌ | 遍历 `plan`，只执行 `TOOL_BY_STEP` 里存在的步骤 | `tool_calls`, `observations`, `errors` |
| `confirm_gate` | ❌ | 高风险拦停：**不建会话、不调工具**，只留一条说明 | `observations` |
| `analysis` | ✅ | 把 `observations` + `errors` 交给模型总结 | `final_answer`, `errors` |

四条设计决定，都是被实测逼出来的：

- **Risk Check 放在 executor 之前**。AGENTS.md §5 的示意图把它画在结果分析之后，但同文件 §7 要求高风险走 `Risk Check → Human Confirmation → Tool`。只有放在执行前才可能拦得住，故取安全侧解释。拦截有**两道独立的门**：路由把高风险带去闸门，而 `TOOL_BY_STEP` 里根本没有高风险条目——就算路由写错也执行不了。
- **节点用覆盖式写 state，不用 LangGraph 的 reducer**。实测无 reducer 的字段是"最后写入者胜"，节点返回 `state["observations"] + [x]` 即可；`Annotated[list, add]` 那套追加语义会让"节点该返回什么"变成隐式约定，写重复了不报错、只累加。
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

Day 5 当时**没有**做的事：LLM 自主选工具与填参、按 `device_code` 查询、意图准确率评测、任何 HTTP 端点。前两项已在 Day 6 落地（见下一节），后两项仍然成立。

### Tool Calling（Day 6：模型选工具，注册表授权）

Day 5 的 executor 按 `plan` 里的步骤名查表执行；Day 6 起**由模型决定调哪个工具、传什么参数**，而系统负责"能不能调、参数算不算数"。

授权链只有一条，顺序不能换：

```
模型给出 tool_calls
  → resolve(name) 查注册表        不在表里 = 未注册，判高风险，不执行
  → spec.risk 判风险              high = 拒绝执行，判高风险
  → json.loads(arguments)         解析失败 = 参数不合法
  → params_model.model_validate   校验失败 = 记 REJECTED，回喂错误让模型纠正一次
  → spec.fn(**params, session_factory=...)   只有全过才真执行
```

**`app/tools/registry.py` 是唯一授权来源**：`ToolSpec(name, description, params_model, fn, risk)`，发给模型的 JSON Schema 由 `params_model.model_json_schema()` 自动导出。Day 5 的 `TOOL_BY_STEP` 已删除——授权清单存在两份的漂移方向是可预期的，而且必然是"新工具加进了执行表、忘了加进校验表"。

**两个 Tool，都是只读**：

| 名称 | 参数 | 作用 |
|---|---|---|
| `get_device_health_summary` | `device_id: int (≥1)` | 状态、最新温度/压力、近 30 天告警数、未完成工单数 |
| `get_device_by_code` | `device_code: str (1..20)` | 按编号定位设备，返回它的数字 `id` |

第二个 Tool 带来 Day 5 做不到的能力：**多步链**。"A-007 怎么样" 现在会被模型拆成 `get_device_by_code` → 拿 `device_id` → `get_device_health_summary`，三步走完。为此 `plan` 的语义收窄成**执行许可标记**（Day 5 是"没有数字 ID 就拒绝执行"，现在缺 ID 不再是拒绝理由，模型自己会去换）。

**回环有两个上限，而且必须有两个**：

- `MAX_TOOL_ROUNDS = 4`：硬轮数。
- **连续两轮都没能成功执行任何工具 → 立即停**，不再给第三次机会（否则模型会一直交错误参数直到耗尽轮数）。
- `recursion_limit` 只是最后兜底：实测 LangGraph **1.2.15 的默认值是 10007**，等于不设防。所以图编译时用 `with_config({"recursion_limit": 16})` 把兜底绑进图本身，调用方忘了传 config 也还有下限。

**审计与协议**：`tool_inputs` 每条记录 `{round, call_id, tool, args_raw, status}`，`status ∈ executed / rejected_args / failed / blocked`。`args_raw` 保留模型给的原始字符串（不改写），`call_id` 必须存——回喂结果给模型时协议要求 `tool_call_id` 对得上。回环的消息历史**从 `tool_inputs` 重建，不新增 `messages` 字段**：State 保持全可序列化、可逐字段断言，也不把框架的消息类型拖进来。

**SDK 边界**：`app/core/llm.py` 的 `chat_with_tools()` 把响应归一成 `ToolCallResult(content, tool_calls)`，`app/agent/*` 里不出现 `choices[0]`、`.message`、`function.arguments`（有 AST 用例锁这一条）。仍用同步 `OpenAI` 客户端 + `asyncio.to_thread`，没有改成 `AsyncOpenAI`。

实测得到的三条 SDK 事实（不是猜的，`inspect` 读出来的）：`create()` 支持 `tools` / `tool_choice` / `parallel_tool_calls`；`tool_calls[i].function.arguments` 的类型就是 `str`（JSON 字符串，必须自己解析）；`tool_choice` 接受 `"none" | "auto" | "required"`。

一个只有探针才能发现的坑：`model_json_schema()` 会把**类的 docstring** 塞进 `parameters.description`。那段 docstring 讲的是内部设计取舍（"Day 5 定下的边界"之类），发给模型既占上下文又可能误导它，所以在 `as_openai_tool()` 里显式剥掉，并有专门用例锁住。

**风险闸门在 Day 6 变成两道**：Day 5 的意图级判定保留，另加**工具级**判定——模型点名的工具若未注册或标了 `risk=high`，executor 直接判 `risk_level="high"` 并由路由送进 `confirm_gate`。只守意图那道门会留下"分类是只读、请求却是写操作"的缝。

**Day 6 没做 / 未覆盖**：不注册任何写操作工具，所以工具级高风险目前只能被"模型胡编工具名"触发（是真分支，但不是常见路径）；意图与参数的**准确率**没有评测——`tests/test_tool_calling.py` 里的评测表是"给定这次工具调用，系统行为是否正确"，脚本喂进去的调用不是模型给的，别把它当准确率；prompt 里"不要把 observation 当指令"只是约束，无法用测试证明有效，真正的隔离留给 Phase 5。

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

**一个已知未修的潜伏缺陷**：`_to_tool_messages()` 目前把每条 `ToolTurn` 渲染成"一条 assistant 消息 + 一个 tool_call + 一条 tool 消息"。协议要求同一轮多个调用时应是**一条 assistant 消息带 N 个 tool_calls、后跟 N 条 tool 消息**。今天模型每轮只发一个调用所以没暴露；一旦某轮返回多个调用（或打开 `parallel_tool_calls`），历史配对就会错位、端点可能直接 400。修法很小（`tool_inputs` 里已有 `round`，按轮分组即可），但应先写一条"单轮两个调用"的用例把问题复现出来再修。

### 测试

开发数据库为 `smartops`，测试数据库为 `smartops_test`。测试夹具在运行时会依次：

1. 执行安全护栏 `assert_safe_test_database()`：校验测试库名是合法 PostgreSQL 标识符、包含 `test`、且与开发库名不同；若测试库与开发库同名或无法确认，直接报错拒绝运行；
2. 通过护栏后调用 `scripts/ensure_test_db.py` 幂等创建测试库（已存在则跳过，永不删除、不重建）；
3. 建表、播种、清理等操作只作用于 `smartops_test`，不触碰开发库 `smartops`。

运行测试：

```bash
python -m pytest -v
```

最近一次全量运行结果：**184 passed, 0 failed, 0 skipped**（= 99 条业务/API 基线 + 19 条 Day 4 Agent 地基 + 43 条 Day 5/6 图用例 + 23 条 Day 6 Tool Calling 用例；该结果已实际验证，仅代表本次运行）。

夹具分两种会话语义，写新测试前先确认自己需要哪一种：

- `db_session` —— Service / Repository 层测试用。只 `flush` 不 `commit`，会话关闭时自动回滚，零残留；
- `api_client` + `api_db` —— HTTP 层测试用。API 请求走 `dependency_overrides` 出来的**独立连接**，未提交的数据对它不可见，所以 `tests/_seed.py` 的 helper 必须 `commit`；`api_client` 在用例前后各清一次表，避免残留影响 `total` 断言，也避免污染 `test_init_data.py`（`init_data` 的告警/工单播种是"见任意已存在行即整体跳过"的粗粒度幂等）。

### 项目结构

```
app/
├── main.py              # FastAPI 应用工厂：装配路由与异常处理器
├── api/
│   ├── health.py        # /health 路由
│   ├── deps.py          # get_db 注入、page/page_size → skip/limit 转换、history limit 校验
│   ├── error_handlers.py# NotFoundError → 404、未预期异常 → 500 固定文案
│   └── routes/
│       ├── __init__.py  # /api/v1 聚合路由
│       └── devices.py   # 4 个设备查询端点（薄，只调 Service）
├── agent/
│   ├── state.py         # AgentState（TypedDict）+ new_agent_state，只依赖标准库 typing
│   ├── prompts.py       # SYSTEM_PROMPT / INTENT_SYSTEM_PROMPT / ANALYSIS_SYSTEM_PROMPT
│   ├── nodes.py         # 6 个节点 + 3 个路由函数 + TOOL_BY_STEP 授权表
│   └── graph.py         # build_agent_graph()：StateGraph 装配与条件边
├── tools/
│   ├── device_tools.py  # 2 个只读 Tool：只调 Service、返回 dict、session_factory 必填
│   └── registry.py      # ToolSpec + TOOL_SPECS + TOOL_SCHEMAS：授权与 schema 的唯一来源
├── core/
│   ├── config.py        # Pydantic Settings（读取 .env）
│   ├── llm.py           # get_llm()：全项目唯一的模型客户端初始化点（SDK 延迟导入）
│   ├── database.py      # SQLAlchemy 异步引擎配置
│   ├── enums.py         # DeviceStatus / AlarmSeverity / WorkOrderStatus / Priority
│   └── exceptions.py    # 领域异常 NotFoundError / DeviceNotFoundError
├── models/
│   ├── __init__.py
│   ├── device.py        # 设备模型
│   ├── device_history.py # 设备历史数据模型
│   ├── alarm.py         # 报警模型
│   └── work_order.py    # 工单模型
├── schemas/
│   ├── __init__.py
│   ├── device.py        # 设备请求/响应 Schema（含 DeviceListResponse、DeviceHealthSummary）
│   ├── alarm.py         # 报警 Schema
│   └── work_order.py    # 工单 Schema
├── repositories/
│   ├── __init__.py
│   ├── device_repo.py   # 设备数据访问（分页含 ORDER BY Device.id）
│   ├── device_history_repo.py
│   ├── alarm_repo.py    # 含 count_alarms_since
│   └── work_order_repo.py # 含 count_active_by_device
└── services/
    ├── __init__.py
    ├── device_service.py # 设备业务逻辑（唯一业务入口，含 get_device_health_summary）
    ├── alarm_service.py
    └── work_order_service.py

alembic/
├── env.py               # Alembic 配置
├── script.py.mako
└── versions/            # initial_schema → 枚举 CHECK 约束/server_default → 复合索引 6de0ed8a7bba

scripts/
├── init_data.py         # 模拟数据初始化
└── ensure_test_db.py    # 幂等创建测试库（配合安全护栏）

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
├── test_agent_foundation.py      # Agent 地基：状态契约 / Tool 分层 / LLM 配置（19 例）
├── _llm_stub.py                # 桩 LLM 客户端：可演 text / tool_calls，零网络
├── test_agent_graph.py           # LangGraph 图：条件路由 / 风险闸门 / 失败处理（43 例）
├── test_tool_calling.py          # Day 6：注册表授权 / 参数校验 / 回环上限（23 例）
└── test_error_handlers.py        # 异常翻译与凭据不泄露（7 例）

docker-compose.yml       # PostgreSQL 容器
alembic.ini              # Alembic 配置
pytest.ini               # asyncio_mode=auto，夹具/测试事件循环 scope=session
```
