---
name: smartops-daily-phase-workflow
description: >-
  SmartOps-Agent 项目按日/按阶段开发的标准化流程。当用户说"开始 Day N"、"继续 Phase N"、
  或给出当天开发任务时触发。涵盖环境检查（固定 conda 环境）、阅读 AGENTS.md、
  输出六段式计划并等待确认、最小实现、依赖安装、pytest、uvicorn 冒烟验证、汇报。
---

# SmartOps Daily/Phase Workflow

Reusable playbook for incrementally developing the SmartOps-Agent project (`D:\-AI-Agent`) one Day / Phase at a time.

## 1. Environment

Always use the fixed conda environment. Never use global Python, never create a venv.

| Item | Value |
|---|---|
| Python executable | `D:/anaconda3/envs/agentops/python.exe` |
| Python version | 3.12.15 |
| pip | `D:/anaconda3/envs/agentops/python.exe -m pip` |
| pytest | `D:/anaconda3/envs/agentops/python.exe -m pytest` |

Check at the start of every session:

```bash
D:/anaconda3/envs/agentops/python.exe --version
git --version
docker --version   # report status; missing Docker does NOT block current work
```

## 2. Read AGENTS.md

The project specification file is **`AGENTS.md`** (not `AGENT.md`). Read it before planning. Extract:

- Current Phase's scope and goals
- Forbidden items for the current Phase (e.g., Phase 1 forbids PostgreSQL, Redis, Milvus, LangGraph, RAG, Tool Calling, Human-in-the-loop, Prometheus, Grafana)
- Architecture rules and layering constraints

`AGENTS.md` is the authoritative source. If any instruction in this skill conflicts with `AGENTS.md`, follow `AGENTS.md`.

## 3. Six-Section Plan (stop and wait for confirmation)

Before writing any code, output these six sections and **stop**. Do not proceed until the user explicitly confirms.

1. **当前项目状态** — `git status`, existing files, recent commits
2. **环境检查结果** — Python / Git / Docker status table
3. **实现计划** — minimal changes needed for this Day/Phase, referencing `AGENTS.md` constraints
4. **预计新增文件** — complete list of new files to create
5. **预计修改文件** — complete list of existing files to modify (if none, say so)
6. **潜在问题** — version conflicts, missing tools, Phase forbidden list reminder

## 4. Minimal Implementation

After user confirms the plan:

- Implement only what the plan specifies
- Follow `AGENTS.md` layering: API → Agent → Tool → Service → Repository → Database
- Do not touch forbidden items for the current Phase
- Do not modify files outside the plan
- Use type hints, Pydantic v2, async I/O where applicable

## 5. Verify (three steps, all required)

### 5a. Install dependencies

```bash
D:/anaconda3/envs/agentops/python.exe -m pip install -r requirements.txt
```

### 5b. Run tests

```bash
D:/anaconda3/envs/agentops/python.exe -m pytest
```

All tests must pass. Fix failures before proceeding.

### 5c. Smoke test with real server

```bash
# Start uvicorn on a temp port in background
D:/anaconda3/envs/agentops/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port <temp_port>

# Smoke test
curl http://127.0.0.1:<temp_port>/health

# Kill server after verification
```

Verify the endpoint returns expected response. Report the result.

## 6. Report

After verification, report:

1. **新增文件** — list of created files
2. **修改文件** — list of modified files
3. **测试结果** — pytest pass/fail count
4. **冒烟结果** — uvicorn + curl outcome
5. **遗留事项** — warnings, uncommitted files, next Phase prerequisites
