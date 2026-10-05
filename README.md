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
