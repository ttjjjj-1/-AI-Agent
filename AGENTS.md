\# SmartOps-Agent



\## 1. Project Goal



SmartOps-Agent is an enterprise-oriented AI Agent platform for intelligent device operations and maintenance.



The system should support:



\- Device status query

\- Device history query

\- Alarm query and analysis

\- Fault diagnosis

\- Equipment manual / SOP retrieval

\- Work order creation and query

\- Daily maintenance report generation

\- Device configuration

\- High-risk device control with human confirmation



\---



\## 2. Core Architecture



The overall architecture is:



User

→ FastAPI

→ LangGraph Agent

→ Intent Recognition

→ Task Planning

→ Tool Calling / RAG

→ Business Service

→ Database / Vector Database

→ Result Processing

→ Final Answer



Main components:



\- FastAPI

\- Pydantic

\- LangGraph

\- PostgreSQL

\- Redis

\- Milvus

\- BGE-M3

\- Reranker

\- Prometheus

\- Grafana

\- Docker Compose



\---



\## 3. Project Layering



Use the following dependency direction:



API

↓

Agent

↓

Tool

↓

Service

↓

Repository

↓

Database



RAG should be independently modularized:



RAG Pipeline

├── Query Rewrite

├── Embedding

├── Retrieval

├── Reranking

├── Context Assembly

└── Citation



\---



\## 4. Strict Architecture Rules



1\. Agent nodes must not directly access PostgreSQL.

2\. Agent nodes must not directly execute business logic.

3\. Tools must call Service layer.

4\. Business logic belongs in Service layer.

5\. Database access belongs in Repository / data access layer.

6\. API routes should remain thin.

7\. RAG logic must remain independent from business services.

8\. LLM initialization must be centralized.

9\. Configuration must come from environment variables.

10\. Never hard-code API keys or passwords.

11\. High-risk operations must require Human-in-the-loop confirmation.



\---



\## 5. Agent Design



Use LangGraph.



Agent state must be explicit and typed.



The graph should support conditional routing.



Typical flow:



START

→ Intent

→ Planner

→ Executor

→ Result Analysis

→ Risk Check

→ Final

→ END



The Agent may route to:



\- Device Tools

\- Alarm Tools

\- Work Order Tools

\- Report Tools

\- RAG Tools

\- Control Tools



Do not create a fake Agent that simply calls tools in a fixed sequence.



The Agent should make routing decisions based on the task and intermediate results.



\---



\## 6. Tool Design



Every Tool must:



\- Have a clear name

\- Have typed parameters

\- Validate parameters with Pydantic

\- Return a structured result

\- Handle exceptions safely

\- Avoid directly accessing the database

\- Tools may additionally be exposed via MCP protocol for external AI clients.


Examples:



\- get\_device\_status()

\- get\_device\_history()

\- get\_alarm\_records()

\- create\_work\_order()

\- generate\_daily\_report()

\- configure\_threshold()

\- control\_device()

\- search\_manual()

\- search\_fault\_knowledge()

\- search\_sop()



\---



\## 7. High-Risk Operations



The following operations are considered high risk:



\- Stop device

\- Start device

\- Modify critical threshold

\- Other operations that may affect equipment safety



High-risk flow:



User

→ Agent

→ Risk Check

→ Human Confirmation

→ Tool

→ Service

→ Result



Never bypass human confirmation.



\---



\## 8. RAG Design



RAG should support:



\- Query Rewrite

\- Embedding

\- Vector Retrieval

\- Reranker

\- Context Assembly

\- Citation



Knowledge sources include:



\- Device manuals

\- Maintenance manuals

\- Fault knowledge

\- SOP documents

\- Alarm code manuals



Retrieved answers should provide source information whenever possible.



\---



\## 9. Database



Use PostgreSQL for business data.



Expected entities:



\- Device

\- DeviceHistory

\- Alarm

\- WorkOrder



Do not store temporary agent state in PostgreSQL unless explicitly required.



Redis should be used for:



\- Session

\- Cache

\- Short-term memory



LangGraph checkpointing should be used for Agent state.



\---



\## 10. Coding Standards



\- Python 3.12+

\- Type hints required

\- Pydantic v2

\- SQLAlchemy 2.0

\- Prefer async I/O

\- Small and readable functions

\- Clear naming

\- Avoid unnecessary abstractions

\- Avoid unnecessary dependencies

\- Keep modules cohesive



\---



\## 11. Testing



Every non-trivial feature should have tests.



Prefer:



\- pytest

\- pytest-asyncio

\- httpx for API testing



At minimum test:



\- Success cases

\- Invalid parameters

\- Error handling

\- Tool behavior

\- Service behavior

\- Agent routing when practical



\---



\## 12. Development Workflow



Implement incrementally.



Do NOT generate the entire project in one task.



For every task:



1\. Inspect existing files.

2\. Explain the implementation plan briefly.

3\. Make the smallest reasonable changes.

4\. Avoid unrelated modifications.

5\. Run relevant tests.

6\. Fix failures.

7\. Report changed files.

8\. Report test results.

9\. Report remaining issues.



\---



\## 13. Important Restrictions



Do not:



\- Rewrite the entire project without approval

\- Delete working code without explanation

\- Introduce frameworks without necessity

\- Hard-code secrets

\- Put database access inside Agent nodes

\- Put business logic inside API routes

\- Implement fake functionality while pretending it is production functionality



For features that depend on unavailable real devices, use clearly labeled mock/simulation implementations.



\---



\## 14. Documentation



Important architecture decisions should be documented.



README should eventually include:



\- Project overview

\- Architecture

\- Features

\- Tech stack

\- Installation

\- Configuration

\- API usage

\- Agent workflow

\- RAG workflow

\- Demo examples

\- Docker deployment

\- Testing



\---



\## 15. Current Development Strategy



Build in this order:



Phase 1

Project foundation



Phase 2

PostgreSQL + mock device platform



Phase 3

LangGraph Agent



Phase 4

Tool Calling



Phase 5

RAG



Phase 6

Agent + RAG + Tools



Phase 7

Memory



Phase 8

Human-in-the-loop



Phase 9

Observability



Phase 10

Docker + tests + documentation



Never skip directly to the final architecture unless explicitly requested.

