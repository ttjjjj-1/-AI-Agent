---
name: smartops-backend
description: SmartOps-Agent 后端业务开发规范，适用于 FastAPI、Pydantic、SQLAlchemy、PostgreSQL、Repository、Service、CRUD 和业务数据层开发。
---

# SmartOps Backend

## 1. Responsibility

负责 SmartOps-Agent 的后端业务层开发，包括：

- FastAPI API
- Pydantic Schema
- SQLAlchemy ORM
- PostgreSQL
- Repository
- Service
- CRUD
- 数据关系

不负责：

- LangGraph Agent
- RAG
- Milvus
- Agent Memory
- Prometheus/Grafana

---

## 2. Architecture

遵循：

API
↓
Service
↓
Repository
↓
SQLAlchemy
↓
PostgreSQL

API 必须保持薄。

禁止 API Route 直接访问数据库。

---

## 3. FastAPI

要求：

- 使用 APIRouter
- 使用 response_model
- 使用明确的 Request / Response Schema
- API 错误使用统一异常处理机制
- 路由只负责 HTTP 层逻辑

不要把业务逻辑写在 Router 中。

---

## 4. Pydantic

要求：

- 使用 Pydantic v2
- 输入和输出必须定义 Schema
- 不直接返回 ORM 内部对象作为 API 契约
- 对外 API 使用明确的 Response Model

---

## 5. SQLAlchemy

要求：

- 使用 SQLAlchemy 2.0
- 优先使用 ORM
- 数据库访问集中在 Repository
- 优先使用 async API
- 避免 N+1 查询
- 明确定义 ForeignKey 和 relationship

---

## 6. Repository

Repository 只负责数据访问。

允许：

- 查询
- 新增
- 修改
- 删除
- 分页
- 条件过滤

不允许：

- 复杂业务判断
- LLM 调用
- Agent 决策
- HTTP 层逻辑

---

## 7. Service

Service 负责业务逻辑。

例如：

- 设备状态查询
- 告警分析
- 工单创建
- 设备维护业务逻辑

Service 可以调用 Repository。

Service 不应该直接处理 HTTP Request。

---

## 8. 数据库模型

SmartOps 核心实体包括：

- Device
- DeviceHistory
- Alarm
- WorkOrder

优先建立清晰的 1:N / N:1 关系。

---

## 9. 测试要求

新增后端功能至少验证：

- 正常情况
- 参数错误
- 空数据
- 数据不存在
- 数据库异常
- 边界条件

运行 pytest 后才能认为功能完成。

---

## 10. 修改原则

- 优先修改最少文件
- 不重写现有模块
- 不增加无必要抽象
- 不引入无必要依赖
- 保持现有分层