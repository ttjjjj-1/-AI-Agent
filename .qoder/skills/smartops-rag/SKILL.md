---
name: smartops-rag
description: SmartOps-Agent 企业设备知识库与 RAG 开发规范，适用于文档解析、Chunk、Embedding、Milvus、Reranker、Context Assembly 和 Citation。
---

# SmartOps RAG

## 1. Pipeline

Query
→ Query Rewrite
→ Embedding
→ Vector Retrieval
→ Reranker
→ Context Assembly
→ LLM
→ Citation

---

## 2. Knowledge Sources

支持：

- 设备手册
- 维护手册
- 故障知识
- SOP
- 报警代码
- 巡检规范

---

## 3. Document Processing

必须保留文档来源信息。

Chunk 必须尽可能保留：

- source
- page
- section
- document_type
- device_type

---

## 4. Retrieval

默认：

1. Query Rewrite
2. Embedding
3. Milvus Top-K
4. Reranker
5. Context Assembly

不要仅依赖向量相似度。

---

## 5. Citation

最终答案尽可能提供：

- 文档名称
- 页码
- 章节

禁止伪造引用。

如果检索不到可靠资料，应明确告诉用户知识库没有足够证据。

---

## 6. Quality

关注：

- Recall
- Precision
- Reranker 效果
- Chunk 质量
- Citation 准确性

---

## 7. Testing

必须至少设计：

- 命中测试
- 不相关问题
- 多文档召回
- 相似文档排序
- 无结果场景
- Citation 验证