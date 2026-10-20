"""RAG 检索层：知识源切块、嵌入与检索的可替换接口（Day 12 Step 1A，离线骨架）。

设计依据见 docs/rag-design.md §6.1（接口三条约束）、§5.2（A 案切块）、§5.3（元数据字段）、
§8.4 K-3（跨机型区分只能靠 `device_type` 过滤）。

1A 的边界是硬性的：**不接智谱、不注册 Tool、不动 Agent 图**。本包因此不得依赖
sqlalchemy / app.services / app.models / app.api / app.agent / openai / httpx，
这条由 `tests/test_rag_retriever.py::test_rag_包不得依赖业务层与网络层_agents_md_47` 守着。
"""
