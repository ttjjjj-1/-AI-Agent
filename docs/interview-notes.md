# 面试话术草稿（Day 16）

> 每段按“问题 → 发现 → 修法 → 证据”组织，目标 30 秒内讲完。不要把重点放在“我做了什么”，放在“我发现了什么、为什么这样改”。

## 1. Agent 循环的三层上限

- **问题**：工具调用回环如果没有上界，模型可以一直“再调一次”，而 LangGraph 1.2.15 的默认 `recursion_limit` 实测是 **10007**，在这个量级上等于没有保护。
- **发现**：只靠框架兜底不够，必须在业务层有硬上限；而且“轮数上限”和“连续失败即停”是两件事，前者防慢，后者防错。
- **修法**：`MAX_TOOL_ROUNDS=4` 硬截；连续两轮没有任何成功执行就立即停；最后用 `recursion_limit=18` 作为框架层保险。判据只保留一份，路由和错误记录共用。
- **证据**：上限/停滞回归测试 + 全量 513 passed；真机冒烟也验证了到上限会如实停住，不会无限烧调用。

## 2. RAG 的块级 92.9% vs 节级 60.7%

- **问题**：检索质量到底该看哪个数？块级命中 92.9%（k=5），节级只有 60.7%，看起来像“质量差”。
- **发现**：差额来自粒度，不是检索失败——问答对引用到 `###` 小节，而 A 案按 `##` 切块；用块级命中回答“有没有召回对内容”，用节级命中回答“引用粒度够不够细”，两个口径不能混成一个 KPI。
- **修法**：块级保留为 KPI，节级降为参考指标；不为了让 60.7% 好看去改切块，而是把“节级命中不许当失败率报”写进设计文档。
- **证据**：48 块、59 条问答对；层 1 检索 harness 同时输出两个口径；`docs/rag-design.md` §12.11。

## 3. 记忆的三层验证：存储、检索、应用

- **问题**：长期记忆“写进去了”不等于“用上了”。最初让模型自己管理 key，结果一次写成 `report_style_for_workshop_A`、读成 `report_style`，另一次把省略 key 写成字面字符串 `"null"`。
- **发现**：存储/检索层可以靠数据库保证，但应用层不能靠 prompt 劝模型主动召回；两个模型对照都失败，说明不是单一模型能力问题。
- **修法**：方案 A 服务端生成 key、recall 读全部；方案 C 把用户原话直接存、`turn_start` 自动召回进 `long_term_memory`、analysis 结构化输入，CS1 用关键词/顺序/“按您的偏好”语义判分。
- **证据**：CS1 `0826` 一次闭环（9 次调用，`form_gate=0`、`verdict=1`）；481→513 测试；G-17 只标“已缓解”，仍是单样本、依赖模型。

## 4. HITL 的 N-9 探针

- **问题**：LangGraph 的 `interrupt()` 暂停后，怎么保证“人工确认”没有被状态更新绕过？
- **发现**：`aupdate_state` 会把 `snapshot.interrupts` 清空，但 `Command(resume=...)` 仍能恢复；`as_node="confirm_gate"` 会把 update 伪装成节点完成，直接跳过闸门。
- **修法**：pending 只认 `snapshot.interrupts`；`app/` 内禁止 `update_state`（AST 守卫 + 有牙测试）；闸门零副作用，只读 state + `interrupt()`；`approval_id` 用确定性哈希绑定 blocked 调用，resume 体不能改参数。
- **证据**：N-9 语义回归 + 40 条 HITL 测试；HTTP 冒烟 pending → confirm；D-3 再补意图级提案。

## 5. 可观测性的职责分离：Memory 不是 Trace

- **问题**：Agent 已经有 `history` / `tool_inputs`，为什么还要单独做事件层？把事件塞进 State 不是更省事？
- **发现**：State 是“驱动下一轮行为”的结构，事件是“事后归因/审计”的结构；混在一起会让每个节点多写字段、让状态契约和事件契约互相污染，而且 Memory 的 reducer/切片规则会被审计需求带偏。
- **修法**：`TraceStore` 独立、事件不进 State；节点只 `record()`，API 请求结束后批量落 PG；用 ContextVar 按请求隔离；HITL 暂停/恢复记两条 run；记录失败 fail-open。
- **证据**：`agent_runs/agent_events` 两表 + 查询端点；513 passed；真机 10 次冒烟里 D-3 的 `tool_gated(source=proposal)` 与 `tool_executed(execute_approved)` 都能查到。

## 6. 两套存储后端为什么合理

- **问题**：业务数据用 SQLAlchemy + asyncpg，checkpoint 又用 PostgresSaver + psycopg3；为什么不共用一套池、一套表？
- **发现**：checkpoint 的 `checkpoints / checkpoint_writes / checkpoint_blobs`、序列化格式和 `checkpoint_migrations` 是 LangGraph 的内部契约；业务表（设备、告警、工单、run）是我们的领域契约。把 checkpoint 抄进 Alembic 等于维护第二份 schema，LangGraph 一升级就漂移；两个驱动只是同一个 PostgreSQL 的两种访问栈，不是两个数据库。
- **修法**：生产用官方 `AsyncPostgresSaver`，lifespan 管 psycopg 池和 `setup()`；业务表继续 Alembic；测试默认 `MemorySaver`，8 条专项测试连 checkpoint 库（4 M-9 + 4 G-9）；不引入 Redis。
- **证据**：524 passed；真实两进程 8 次调用，第二轮“那台机器”解析成 3 号机；HITL 真机 resume 因 8/8 预算未跑，桩测覆盖 pending；Day 17 并发 confirm 一 200 一 409 `confirmation_in_progress`。

## 7. Query Rewrite：规则先判、LLM 后补、失败降级

- **问题**：多轮对话里「比正常范围高多少」这种问句自身没有任何设备/机型信息，直接拿去 embedding，检索层凭什么找到对的手册？
- **发现**：Day 12 的 T3 能答对靠的是两条旁路——intent 层已解析出 `device_id=3`、过滤条件由代码查库确定，query 原文其实没变。真正无锚点的问法在检索上是裸奔：离线对比里同一条 query 原样检索**进不了 top-5**，补上「3 号机」后第 5 位命中目标参数表。还发现 T3 真机 calls=9 与基线一致——模型自己给的 query 已带设备号，规则跳过按设计生效。
- **修法**：在 `search_knowledge` 工具内部做前置改写（RAG 流水线第一段，模块在 `app/rag/rewrite.py`）；规则先判（数字 / `A-\d{3}` / 五个机型词 → 跳过，零成本），无 history 也跳过，只有既无锚点又有上下文才调一次模型；改写失败 fail-open 用原 query；结果 cap 200 字符；可观测块 `query_rewrite{original, rewritten, skipped, reason}` 随工具返回给模型和用户。
- **证据**：12 条新测试（551 passed）；离线对比 4 条指代 query：1 条由未命中变命中、2 条持平、1 条名次 2→3 仍命中；T3 verdict=1、49.68 答对、`rag_measure_hit=True`；T1 verdict=1 无回归。

### 追问预案

- **追问 A：「为什么不在 Agent 层统一改写所有检索？」**
  答：executor 是工具无关的通用节点，在它里面加 search_knowledge 专属分支等于把业务逻辑塞进 Agent 层，违反分层；而且改写所需的 history 与机型过滤都已在工具侧可得。放工具内部的代价是只有这一个检索工具受益——当前也只有这一个；真出现第二个检索工具时，把 `QueryRewriter` 作为共享依赖注入即可，不用改分层。
- **追问 B：「改写错了怎么办？模型把『那台机器』解到错设备，检索还会返回看起来正常的块。」**
  答：三层兜底——① 规则跳过让自带设备号的问句根本不进改写；② 提示词只喂最近 1–2 轮且要求保留原问题全部约束，降低漂移面；③ `query_rewrite` 块把改写前后都暴露给模型和用户，配合 T 系评测能归因到具体一次改写。我们没做的是"改写结果二次校验"（比如用规则核对设备号是否来自 history），那是在错误代价被实际观测到之前不提前加复杂度——目前离线对比里 4/4 改写方向正确。
