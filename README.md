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

## 快速开始（Day 1：项目基础设施）

### 环境要求

- Python 3.12+（conda 环境：`agentops`）
- Git

> 当前阶段仅包含 FastAPI 基础项目、`/health` API、Pydantic Settings 和 pytest 测试。
> Agent / RAG / 数据库等组件将在后续 Phase 逐步引入。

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

```bash
python -m pytest tests -v
```

### 项目结构

```
app/
├── main.py          # FastAPI 应用工厂
├── api/
│   └── health.py    # /health 路由
└── core/
    └── config.py    # Pydantic Settings（读取 .env）
tests/
└── test_health.py   # health API 测试
```
