# -AI-Agent
An enterprise-grade AI Agent for intelligent device operations and maintenance, featuring RAG knowledge retrieval, Tool Calling, fault diagnosis, work-order automation, device control, memory, and observability.
基于 LangGraph 构建面向智能设备运维场景的企业级 AI Agent，通过 RAG、Tool Calling、Memory 和 Human-in-the-loop 实现设备查询、故障诊断、SOP 检索、工单管理、运维报告及高风险设备控制，并结合 PostgreSQL、Redis、Milvus 和 Prometheus/Grafana 构建完整的数据与可观测性体系。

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

## 快速开始（Day 1-2：项目基础设施 + 数据库层）

### 环境要求

- Python 3.12+（conda 环境：`agentops`）
- Docker Desktop（用于 PostgreSQL）
- Git

> 当前阶段已完成：FastAPI 基础项目、PostgreSQL + SQLAlchemy 2.0 异步数据库层、Alembic 迁移、4 个核心 Model、Repository/Service 层、模拟数据生成。
> Agent / RAG / Tool Calling 等组件将在后续 Phase 逐步引入。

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

### 初始化模拟数据

```bash
set PYTHONPATH=.
python scripts/init_data.py
```

这将创建：
- 30 台设备（A-001 到 A-030）
- 每台设备 150 条历史记录（共 4500 条）
- 报警记录（warning/fault 设备）
- 15-20 个工单

### 运行

```bash
uvicorn app.main:app --reload
```

### API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查，返回 `{"status": "ok", "app_name": ..., "version": ...}` |
| GET | `/docs` | Swagger UI（FastAPI 内置） |

### 测试

开发数据库为 `smartops`，测试数据库为 `smartops_test`。测试夹具在运行时会依次：

1. 执行安全护栏 `assert_safe_test_database()`：校验测试库名是合法 PostgreSQL 标识符、包含 `test`、且与开发库名不同；若测试库与开发库同名或无法确认，直接报错拒绝运行；
2. 通过护栏后调用 `scripts/ensure_test_db.py` 幂等创建测试库（已存在则跳过，永不删除、不重建）；
3. 建表、播种、清理等操作只作用于 `smartops_test`，不触碰开发库 `smartops`。

运行测试：

```bash
python -m pytest -v
```

最近一次全量运行结果：**34 passed, 0 failed, 0 skipped**（该结果已实际验证，仅代表本次运行）。

### 项目结构

```
app/
├── main.py              # FastAPI 应用工厂
├── api/
│   └── health.py        # /health 路由
├── core/
│   ├── config.py        # Pydantic Settings（读取 .env）
│   └── database.py      # SQLAlchemy 异步引擎配置
├── models/
│   ├── __init__.py
│   ├── device.py        # 设备模型
│   ├── device_history.py # 设备历史数据模型
│   ├── alarm.py         # 报警模型
│   └── work_order.py    # 工单模型
├── schemas/
│   ├── __init__.py
│   ├── device.py        # 设备 Pydantic Schema
│   ├── alarm.py         # 报警 Schema
│   └── work_order.py    # 工单 Schema
├── repositories/
│   ├── __init__.py
│   ├── device_repo.py   # 设备数据访问
│   ├── device_history_repo.py
│   ├── alarm_repo.py
│   └── work_order_repo.py
└── services/
    ├── __init__.py
    ├── device_service.py # 设备业务逻辑
    ├── alarm_service.py
    └── work_order_service.py

alembic/
├── env.py               # Alembic 配置
├── script.py.mako
└── versions/            # 迁移脚本

scripts/
├── init_data.py         # 模拟数据初始化
└── ensure_test_db.py    # 幂等创建测试库（配合安全护栏）

tests/
├── conftest.py          # pytest 夹具（安全护栏 + 测试库供给）
├── _db_guard.py         # 测试数据库安全护栏
├── test_db_guard.py     # 安全护栏测试
├── test_health.py       # health API 测试
├── test_models.py       # 模型测试
├── test_repositories.py # 仓库层测试
├── test_services.py     # 服务层测试
└── test_init_data.py    # 初始化与幂等性测试

docker-compose.yml       # PostgreSQL 容器
alembic.ini              # Alembic 配置
```
