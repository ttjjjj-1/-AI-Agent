---
name: smartops-agent
description: SmartOps-Agent 的 LangGraph Agent 开发规范，适用于 Agent State、意图识别、任务规划、条件路由、Tool Calling、结果分析和高风险操作。
---

# SmartOps Agent

## 1. Responsibility

负责：

- LangGraph
- Agent State
- Intent Recognition
- Task Planning
- Conditional Routing
- Tool Calling
- Result Analysis
- Risk Assessment
- Human-in-the-loop

---

## 2. Agent must be real

禁止把固定调用链包装成 Agent。

Agent 必须可以根据：

- 用户输入
- 当前 State
- Tool 结果
- RAG 结果
- 风险状态

决定下一步操作。

---

## 3. Recommended Graph

START
→ Intent
→ Planner
→ Executor
→ Result Analysis
→ Risk Check
→ Final
→ END

允许通过 Conditional Edge 进行分支。

---

## 4. State

Agent State 必须显式定义。

典型字段：

- user_input
- intent
- device_id
- plan
- tool_calls
- observations
- risk_level
- final_answer

避免使用无结构的大字典。

---

## 5. Tool Routing

Agent 可以决定：

- Device Tool
- Alarm Tool
- Work Order Tool
- Report Tool
- RAG Tool
- Control Tool

不得把 Tool 调用顺序完全写死。

---

## 6. Error Handling

Tool 失败后：

- 不应该立即崩溃
- 将错误写入 State
- 让 Agent 决定是否重试、改走其他路径或向用户说明

禁止无限循环。

---

## 7. High Risk

以下属于高风险：

- 停止设备
- 启动设备
- 修改关键阈值
- 其他可能影响设备安全的操作

高风险流程：

Agent
→ Risk Check
→ Human Confirmation
→ Tool
→ Service
→ Result

不得绕过确认节点。

---

## 8. LLM

LLM 初始化必须统一管理。

禁止在每个 Node 中重复创建客户端。

API Key 必须从环境变量读取。

---

## 9. Testing

至少验证：

- 正确 Intent
- 正确 Route
- Tool 调用正确
- Tool 失败处理
- 多步骤任务
- 高风险操作被拦截
- Human Confirmation 后继续执行

---

## 10. Development Rule

修改 Agent 前：

1. 阅读现有 State
2. 阅读 Graph
3. 阅读相关 Nodes
4. 阅读相关 Tools
5. 说明新增 Node / Edge 的原因
6. 再开始修改