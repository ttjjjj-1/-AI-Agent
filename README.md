# SmartOps-Agent

> 面向智能设备运维场景的 AI Agent：用自然语言查设备、查手册、查工单；高风险操作先停下，等人工确认再执行。

An enterprise-grade AI Agent for intelligent device operations & maintenance, built with FastAPI, LangGraph and PostgreSQL — featuring RAG retrieval, Tool Calling, persistent multi-turn memory, human-in-the-loop control, observability and an MCP server.

**当前定位：演示级完整，不是生产系统。** 主链路可跑、失败可归因、边界有登记；哪些没做、为什么没做，写在[已知边界](#已知边界与路线图)里。

---

## 核心能力

| 能力 | 实现要点 |
|---|---|
| **Agent 编排** | LangGraph 10 节点状态机：意图识别 → 任务规划 → 风险检查 → 工具执行 → 结果分析；6 类意图、6 条条件路由、有界工具回环（4 轮 + 停滞检测） |
| **Tool Calling** | 8 个工具统一注册在 `app/tools/registry.py`（唯一授权源）；模型选工具、填参数，代码做白名单与参数校验 |
| **RAG 检索** | `app/rag/` 独立模块：按 `##` 切块 → embedding → 余弦检索 → 引用输出；检索前做 Query Rewrite 指代消解 |
| **Human-in-the-loop** | `device_control` 走「提案 → pending → 人工确认 → 模拟执行」；确认/取消用 PostgreSQL 事务级 advisory lock 串行化 |
| **记忆** | 短期：LangGraph checkpoint 持久化到 PostgreSQL（重启可恢复）；长期：用户偏好表，跨会话自动召回 |
| **可观测性** | 每次图调用落 `agent_runs` / `agent_events`；`/chat/stream` 以 SSE 推送 `intent / tool / answer / done` |
| **MCP Server** | 零新依赖的 stdio JSON-RPC 适配器，把 2 个只读工具按 MCP 2025-06-18 暴露给外部 AI 客户端 |
| **Docker** | 单阶段镜像（455MB）+ compose（app + postgres）；启动时自动迁移，失败即退出（fail-fast） |

## 架构（仅已实现部分）

```mermaid
flowchart LR
    Client[Client / Swagger] --> API[FastAPI<br/>11 条路由]

    API -->|POST /agent/chat| TS[turn_start]
    subgraph Agent[LangGraph Agent]
        TS --> I[intent<br/>意图 + 设备 ID]
        I --> P[planner]
        P --> R{risk_check}
        R -->|低风险| E[executor<br/>工具回环]
        R -->|device_control| PC[propose_control<br/>只生成提议]
        PC --> G[confirm_gate<br/>interrupt]
        R -->|threshold_change| G
        G -->|人工批准| EA[execute_approved]
        G -->|拒绝 / 取消| A[analysis]
        EA --> A
        E --> A
        A --> TE[turn_end]
    end

    E --> Tools[Tool 注册表<br/>8 个工具]
    Tools --> SVC[Service 层]
    SVC --> REPO[Repository 层]
    REPO --> PG[(PostgreSQL 16)]

    Tools --> RAG[app/rag<br/>切块 / Embedding / 检索 / 改写]
    I --> LLM[智谱 GLM<br/>OpenAI 兼容接口]
    A --> LLM
    RAG -.注入改写函数.-> LLM

    Agent --> CK[(checkpoint 四表)]
    Agent --> OBS[(agent_runs / agent_events)]
    MCP[MCP Server<br/>stdio JSON-RPC] --> Tools
```

两条硬性约束：

- **分层方向固定为 `API → Agent → Tool → Service → Repository → Database`**：Agent 节点不碰数据库，业务逻辑只在 Service，路由保持薄。
- **风险检查在工具执行之前**：AGENTS.md 的流程图把 Risk Check 画在结果分析之后，但只有放在执行前才拦得住高风险操作，这里按安全侧实现。

## 技术栈

| 层 | 选型 |
|---|---|
| Web | FastAPI、Pydantic v2、Uvicorn |
| Agent | LangGraph 1.2、langgraph-checkpoint-postgres |
| 数据 | PostgreSQL 16、SQLAlchemy 2.0（async）、asyncpg、Alembic、psycopg3 |
| LLM / RAG | 智谱 GLM-4.6V（OpenAI 兼容）、embedding-3（1024 维）、进程内余弦检索 |
| 质量 | pytest、pytest-asyncio、httpx、自建真机评测 harness |
| 交付 | Docker、Docker Compose |

## 快速开始

### A. Docker：最快看到服务

```bash
export ZHIPUAI_API_KEY=your_key        # PowerShell: $env:ZHIPUAI_API_KEY="your_key"
docker compose up -d --build
curl http://127.0.0.1:8000/health
```

容器启动时自动执行 `alembic upgrade head`，迁移失败会让容器直接退出；镜像约 455MB。实测 compose 起来后约 3 秒 `/health` 返回 200。

> compose 起的是**空库**；要复现下面的演示数据，请按 B 路径执行数据初始化。

### B. 本地开发：完整演示路径

```bash
conda activate agentops
pip install -r requirements.txt
copy .env.example .env                  # 填入 ZHIPUAI_API_KEY
docker compose up -d postgres
alembic upgrade head
PYTHONPATH=. python scripts/init_data.py
python scripts/run_server.py            # Windows 唯一启动入口
```

- 环境要求：Python 3.12+、Docker Desktop。
- Windows 必须用 `scripts/run_server.py`：psycopg3 不支持默认 `ProactorEventLoop`，直接 `uvicorn app.main:app` 会在启动阶段报错；Linux / macOS 可直接 `uvicorn app.main:app --reload`。
- 配置读取顺序是**环境变量 > `.env`**，Key 已设进系统环境变量时改 `.env` 不会生效。
- 初始化脚本生成 30 台设备、每台 150 条历史、若干告警与工单。

完整的环境变量、迁移验证、Windows 事件循环细节见[开发日志](docs/development-log.md)。

## 10 步演示

```bash
python scripts/demo.py                 # 需要服务已启动 + ZHIPUAI_API_KEY
```

| 步骤 | 展示内容 |
|---|---|
| 1 | `/health` 健康检查 |
| 2 | 自然语言问答：`3 号机怎么样` → 选中工具 → 查库 → 生成答案 |
| 3 | HITL 暂停：`把 3 号机停机` → 返回 `pending_confirmation` |
| 4 | 人工确认 → 执行模拟控制 → 结果分析 |
| 5 | 每次调用落 run：`GET /threads/{id}/runs` 看到 `paused` 与 `ok` |
| 6 | 事件明细：`llm_call / tool_gated / tool_executed / tool_requested` |
| 7 | 工单只读查询：`3 号机有哪些未完成工单` |
| 8 | 节点流 SSE：`intent → tool → answer → done` |
| 9 | Query Rewrite：`比正常范围高多少` → 补全设备指代后命中手册 |
| 10 | 跨会话长期记忆：一个会话写入偏好，另一个会话按偏好汇报 |

真实输出片段（`evals/results/day21-demo-20261029.log`）：

```text
用户：3 号机怎么样
答案：3号机当前状态为故障，最新温度109.68，最新压力2.47，近期告警次数6，活跃工单1。

用户：把 3 号机停机
→ answer_status=pending_confirmation
→ simulated_device_control({"device_id": 3, "action": "stop"})
确认后：停机操作为模拟执行，未向真实设备下发指令。

用户：比正常范围高多少（上一轮聊过 3 号机）
改写：3号机的温度109.68比正常范围高多少
raw 检索命中压缩机手册 §2：False
rewritten 检索命中：True
```

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/api/v1/devices` | 设备分页列表（状态过滤） |
| GET | `/api/v1/devices/{id}` | 设备详情 |
| GET | `/api/v1/devices/{id}/history` | 设备历史数据（按时间倒序） |
| GET | `/api/v1/devices/{id}/health-summary` | 健康摘要（温度/压力/告警数/工单数） |
| POST | `/api/v1/agent/chat` | Agent 多轮会话（`thread_id` 续轮） |
| POST | `/api/v1/agent/chat/stream` | 节点流 SSE |
| POST | `/api/v1/agent/confirm` | 确认 / 拒绝待审批调用 |
| POST | `/api/v1/agent/cancel` | 取消待审批调用 |
| GET | `/api/v1/agent/threads/{thread_id}/runs` | 某会话的 run 列表 |
| GET | `/api/v1/agent/runs/{run_id}` | 单次 run 详情 + 事件流 |

交互式文档：启动后访问 `http://127.0.0.1:8000/docs`。

## 评测与质量

**三层验证，数字都可复跑**（完整 15 行锁定表与验证命令见 [docs/number-lockdown.md](docs/number-lockdown.md)）：

1. **pytest：562 passed, 0 failed, 0 skipped**（2026-10-28）。除功能用例外，还有测试库安全护栏（拒绝连开发库）、AST 结构守卫（依赖方向、状态写入方）、桩 LLM（测试零网络）。
2. **RAG 离线评测**：8 份知识文档、48 块、59 条问答对；块级命中 **92.9%**，节级命中 60.7%——差额是粒度不是召回失败，两个口径分开报。
3. **真机端到端评测**：21 条单轮（核心 19/19）+ 跨轮 T1–T4 + 跨会话 CS1；T3（指代 + 手册判据）`verdict=1`，答案含 `49.68`。评测默认不进 pytest，按 `--max-calls` 硬预算控制成本。

关键数字：8 个工具、11 条路由、2 个 MCP 暴露工具、455MB 镜像、3 秒健康检查、两进程重启后会话恢复（8 次调用验证）。

## 项目结构（精简）

```text
app/
├── api/            # 薄路由：devices / agent / runs，组合根在 deps.py
├── agent/          # state.py / prompts.py / nodes.py / graph.py
├── tools/          # 8 个工具 + registry.py（唯一授权源）
├── rag/            # 切块 / embedding / 检索 / query rewrite（独立模块）
├── services/       # 业务逻辑（唯一业务入口）
├── repositories/   # 数据访问
├── models/         # SQLAlchemy 模型
├── observability/  # TraceEvent / assistant_content 旁路
└── core/           # 配置 / LLM / 数据库 / PostgresSaver

alembic/            # 业务表迁移（checkpoint 四表由 PostgresSaver.setup() 管理）
data/knowledge/     # 8 份合成知识文档 + 59 条问答对
evals/              # 真机评测 harness 与历史结果 CSV
mcp_server/         # stdio JSON-RPC 适配器（只读工具白名单）
scripts/            # 演示 / 初始化 / 启动 / 清理
tests/              # 562 条测试
docs/               # 设计文档 / 数字锁定表 / 面试材料 / 完整开发日志
```

## 设计取舍（三条）

- **风险闸门放在执行之前**：宁可偏离示意图，也不让高风险工具先跑再检查。
- **RAG 与业务层物理隔离**：`app/rag/` 不 import `app.core/services/agent/tools`，有一条 AST 守卫逐模块钉住；嵌入配置由组合根注入。
- **失败要响，不要静默降级**：Key 缺失时请求返回 503 而不是空答案；PostgresSaver 建表失败时应用启动失败，不会悄悄退回内存存储。

## 已知边界与路线图

- **RAG**：检索目前是进程内余弦，Milvus 与 Reranker 未接（`Retriever` 接口已留好替换边界，当前 48 块用精确检索就是最优解）。
- **记忆**：长期记忆只做用户偏好最小版；无 Redis、无 TTL / 删除端点；匿名会话不记忆。
- **设备控制**：`simulated_device_control` 是明确标注的模拟工具，不向真实设备下发指令；`threshold_change` 只拦停、不执行。
- **安全**：没有鉴权，`thread_id` 同时是会话与审批凭据（N-6）；真实部署前必须先加鉴权与审批审计。
- **并发**：单 worker 语义；`confirm` 已用 advisory lock 串行化，`chat` 与 `confirm` 的竞态仍未处理（G3-5）。
- **可观测性**：事件落 PostgreSQL 并可按 run 查询，未接 Prometheus / Grafana；SSE 不支持断线续传（S-13）。
- **蓝图未做项**：报警查询/分析、日报生成、阈值配置、真实设备闭环仍是规划项，不算已完成能力。

完整 50 行缺口登记（含触发条件与处置状态）见开发日志的「已知缺口汇总」一节：[docs/development-log.md](docs/development-log.md)。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/development-log.md](docs/development-log.md) | **完整开发日志（Day 1–24）**：设计取舍、翻车记录、实测证据 |
| [docs/number-lockdown.md](docs/number-lockdown.md) | 数字锁定表：15 行关键数字 + 可执行验证命令 |
| [docs/rag-design.md](docs/rag-design.md) | RAG 语料、切块、嵌入、检索接口与评测口径 |
| [docs/hitl-design.md](docs/hitl-design.md) | HITL 状态机、模拟工具契约、confirm/cancel 语义 |
| [docs/memory-design.md](docs/memory-design.md) | 短期记忆载体、回合边界与切片纪律 |
| [docs/longterm-memory-design.md](docs/longterm-memory-design.md) | 用户偏好、`user_id` 数据流与跨会话召回 |
| [docs/postgres-checkpointer-design.md](docs/postgres-checkpointer-design.md) | PostgresSaver 装配、双轨迁移与风险清单 |
| [docs/streaming-design.md](docs/streaming-design.md) | 节点流 vs token 流、R5 与 R1 决策 |
| [docs/observability-design.md](docs/observability-design.md) | 事件模型与可观测性边界 |
| [docs/http-endpoint-design.md](docs/http-endpoint-design.md) | 聊天端点契约、thread 语义与并发约束 |
| [docs/cross-turn-eval-design.md](docs/cross-turn-eval-design.md) | 跨轮评测两层判定与结果归因 |
| [mcp_server/README.md](mcp_server/README.md) | MCP 协议版本、方法、错误形状与边界 |
| [AGENTS.md](AGENTS.md) | 项目架构规则与开发约束 |

## 测试

```bash
PYTHONPATH=. python -m pytest -q       # 562 passed
```

测试库由安全护栏自动创建并校验，永不触碰开发库；LLM 调用在测试中全部使用桩。
