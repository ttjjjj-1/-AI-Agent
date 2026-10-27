# Agent 可观测性设计（Day 8 Step 3；Day 15 已实现中等版）

**状态：Day 15 已落地中等事件模型（AgentRun + AgentEvent + PG 两表 + HTTP 查询）。**
下文 §1–§9 是 Day 8 的设计原文（保留作决策史）；实际实现与它的差异见 §10。

范围约束：不改 `AgentState` schema、不引入依赖、不改现有 chat/confirm/cancel 响应体。

配套文档：[docs/streaming-design.md](streaming-design.md)（Day 8 Step 5，流式前置设计）。两份是**上下游**关系，不是并列关系：本文定"记什么、记在哪"，那份定"怎么送出去、送之前压不压缩"。同一批编号（R5、R1、N-6）在两处的分工见那份的 §5 对照表。**两份互相引用是刻意的**——单向引用（只有下游指上游）过一段时间就会漂成两份平行论述，双向才锁得住。

---

## 1. 现状：一次 run 到底留下了什么（实测，不是印象）

`app/agent/state.py` 的 11 个字段里，与"发生了什么"有关的只有 4 个：
`intent` / `tool_calls` / `tool_inputs` / `errors`。它们全部只覆盖**工具维度**。

LLM 维度实测为空白，逐条证据：

| 想知道的事 | 现状 | 证据 |
|---|---|---|
| 这次调用重试了几次 | **完全不可见** | `grep finish_reason\|usage app/` 零命中；Step 2 只能靠本地服务器数请求才知道 `max_retries=1 → 2 次` |
| 花了多少 token | **丢弃** | `chat_with_tools()` 只读 `message.content` 与 `message.tool_calls` |
| 为什么停下来了 | **丢弃** | `finish_reason` 未读，`stop` 与 `length`（被截断）无法区分 |
| 哪个模型答的 | **不记录** | `model` 从未写进 state；换模型后无法归因旧答案 |
| 意图分类当时模型说了什么 | **丢弃** | `intent_node` 只存解析后的 `intent`，原始字符串不落盘 |
| 每步耗时 | **产出了但没人用** | `latency_ms` 在 `llm.py:191` 生成，`nodes.py:271` 只读 `result.tool_calls` —— 零消费者 |
| 事件时间戳 | **无** | state 里没有任何时间字段 |
| 一次 run 的关联 id | **无** | 无 `trace_id` / `run_id` |

结论：**`tool_inputs` 是一份不错的工具审计表，但它不是可观测性层。** 它回答"调了哪个工具、参数是什么、成没成功"，不回答"模型侧发生了什么、代价多大、为什么停"。

---

## 2. Q1：一次 Agent run 的事件清单（草案）

```
run_started       一次 ainvoke 开始
node_finished     任一节点返回，记录它写了哪些通道
llm_call          每一次模型请求（含被 SDK 重试的每一次）
tool_requested    模型点名一个工具（早于授权判定）
tool_gated        授权/风险判定结果
tool_executed     真调用工具并拿到结果或异常
route_decision    条件路由的一次选择
run_finished      一次 ainvoke 结束
```

刻意**不含** `node_started`：当前节点都是短函数，成对事件带来的复杂度大于收益；若将来节点内部出现长阻塞（例如 RAG 检索），再补。

---

## 3. Q2：每个事件的字段

| 事件 | 字段 |
|---|---|
| `run_started` | `run_id`, `question`, `model`, `at` |
| `node_finished` | `run_id`, `node`, `round`, `written_channels`, `at` |
| `llm_call` | `run_id`, `purpose`(intent/tool/analysis), `attempt`, `latency_ms`, `finish_reason`, `prompt_tokens`, `completion_tokens`, `model`, `requested_tools`(数量), `at` |
| `tool_requested` | `run_id`, `round`, `call_id`, `name`, `args_raw` |
| `tool_gated` | `run_id`, `call_id`, `decision`(allow/block_unknown/block_high_risk) |
| `tool_executed` | `run_id`, `call_id`, `status`(executed/rejected_args/failed), `result_bytes`, `truncated` |
| `route_decision` | `run_id`, `from_node`, `chosen`, `candidates` |
| `run_finished` | `run_id`, `outcome`(ok/stalled/capped/blocked/failed), `tool_round`, `errors_count`, `answer_chars`, `total_ms` |

三条硬性规则：

1. **`llm_call` 每次尝试一条**（`attempt` 从 1 计）。这是整个设计里唯一能回答"重试到底发生了没有"的手段，也是 Step 2 用一次性脚本才证明的那件事。
2. **事件字段不得含密钥或 DSN**。沿用既有约束：`errors` 只写异常类型名；`args_raw` 是模型自己产生的文本（不含服务端信息）；`result_bytes` 只记**长度**不记内容，内容仍留在 `tool_inputs.result`，避免同一份大结果被存两遍。
3. **事件不参与任何 LLM 上下文构造**。见 §6。

---

## 4. Q3：事件存哪里 —— 两案与代价

### 方案 A：塞进 `AgentState`（新增 `events: list[dict]`）

**先纠正一个我原本准备写下的假代价**：我一度想说"A 会让断言 state 键集合的用例变红"。查过之后不是——`tests/test_agent_foundation.py:83` 与 `tests/test_agent_graph.py:167` 都写成 `set(out) == set(AgentState.__annotations__)`，是**推导式**断言，加字段它们照样绿。所以诚实的结论是：

> **A 不会让任何现有测试变红。** 它的代价全在结构上，不在测试上。

结构代价，具体到位置：

1. **五处静默覆盖风险**。LangGraph 无 reducer 字段是"最后写入者胜"（Day 5 实测），所以 `intent/planner/risk_check/confirm_gate/executor/analysis` 每个节点都必须改成 `events = _restated(state, "events") + [...]` 并加进返回值。漏改任意一处，前面节点的事件会被后面**静默清掉**——这与 N-4（`tool_inputs` 五处追加）是同一类 bug，需要**再配一条 AST 守卫**（"每个节点返回值必须含 events 键"）才算守住。
2. **泄漏扫描面翻倍**。`tests/test_tool_calling.py::test_state_never_carries_exception_details` 的做法是 `json.dumps(整个 state)` 再查 `postgresql`/`asyncpg`/`5432`。事件里含 `args_raw`（模型原文）与 `tool_executed` 元数据，这条用例的输入面直接扩大一倍——不是变红，是**它要扫的东西变多了、有效性需要重新论证**。这是 A 唯一能指到具体测试名的影响。
3. **审计视图和用户视图被焊死在同一份数据里**，与 §6 的方向相反，将来要拆得再改一次 State。
4. state 体积再涨一份（`events` 与 `tool_inputs` 的 `call_id`/`round`/`status` 高度重叠）。

### 方案 B：独立 TraceStore，按 run 分组（推荐）

`build_agent_graph(llm, session_factory, trace=NoopTrace())`，store 只暴露一个方法 `record(event)`。一次 run 的边界就是 collector 实例本身，所以**不需要 `trace_id` 进 State**——这顺带回答了 3.3 的最后一问：`AgentRun` 不是新的 state 概念，它就是"一个 collector + 一个最终 state"的组合，由调用方持有。

代价：

1. **注入点扩散**：`build_agent_graph(` 在测试里有 **30 处调用**（`test_agent_graph.py` 10、`test_tool_calling.py` 18、`test_tool_message_reconstruction.py` 2）。给默认值 `NoopTrace()` 则 0 处会红。
2. 这里要**有意识地接受一处不对称**：`session_factory` 必填无默认（Day 6 决定），而 `trace` 给默认值。理由是二者性质不同——会话工厂给错会**静默读写开发库**（安全问题），trace 不给只是少一份数据（可观测性问题）。把同一条规则套到两者上是形式主义。
3. 需要新定义一个协议类 + 一个内存实现（测试用），约 30 行。
4. 事件不进 state → `test_state_after_run_contains_only_declared_channels` 那类"state 完整性"断言不受污染。

**硬约束（选 B 就必须遵守）：`NoopTrace` 的接口必须和未来的真 Trace 逐字段一致**——方法名、参数名、每个事件的字段名与类型都要是同一份定义（做法：字段定义放在一个 `dataclass`/`Protocol` 里，`NoopTrace` 只实现"什么都不做"，不实现另一套简化签名）。理由是：给默认值换来的是"今天 0 处会红"，但如果占位实现和真实现的接口不同形，等从 `NoopTrace` 换成真 trace 时，那 30 个调用点就从"不用改"变成"逐个改"——默认值省下的成本会连本带利还回去。接口一致性是这笔交易的唯一担保，所以要写进验收，不能只当风格建议。

### 推荐

**B**，且 `trace` 带默认值。决定性理由只有一条：**B 不碰 State schema，A 碰**。而 State schema 是本项目改动代价最高的东西（牵动三个测试文件、`TOOL_INPUT_KEYS` 那类契约、README 多处描述）。

选 B 时留了一个当场无法回答的疑点：**事件不进 State，谁怎么拿到？** Step 5 把它拆成两半回答了。**实时那一半**：LangGraph 1.2.15 实测支持 `stream_mode="custom"`，节点内部可以直接往流里推给调用方/前端（见 [streaming-design.md](streaming-design.md) §1）——A 要做到同样的事，只能把事件写进 State，而那正是 B 避免的事。**事后那一半**：仍然靠上面后端表里的 JSON line 落盘，`custom` 流解决不了"进程早就退出了"。

### 后端选什么（若选 B，实施时）

| 后端 | 用途 | 结论 |
|---|---|---|
| 内存 list | 测试与单次 CLI | **Day 1 就要有**，零依赖 |
| 结构化日志（JSON line） | 事后排查 | 第二步，成本最低的真实落地 |
| Redis | 跨会话/多用户 | **不搭 Day 9 的车**。Day 9 的 Redis 用途是 session/memory，与 trace 的数据形状不同（trace 是 append-only 短生命周期流）。同一天引入两个新后端会让"哪件事坏了"无法归因 |
| PostgreSQL | 长期审计 | 只在出现真实合规要求后考虑，且必须另建表，**绝不动现有 schema** |

---

## 5. 为什么 Day 7 之前没做（三条，最后一条不太体面；第 4 条是 Step 5 之后追加的设计动因）

1. **前半段确实没必要**。Day 4 只有契约、Day 5 只有固定分支，可观测的对象还不存在。给一个没有分支决策的管道加事件流，得到的是空壳。
2. **我一直在临时造轮子而没把它当信号**。三次：Day 7 真机对照时现场包 wrapper 数模型调用次数；Step 2 为证明重试次数而起本地服务器数请求；Day 8 Step 0 发现 `latency_ms` 加了却零消费者。同一件事被临时实现三次，第三次就该承认它需要常驻层——我直到 Step 0 才承认。
3. **一个错误的默认假设**。Day 6 把 `tool_inputs` 设计得相当完整（round/call_id/args_raw/status/result），于是"state 就是审计记录"变成了不证自明的前提，把"事件流"误判成已经有了的东西。实测证明它只覆盖工具维度，LLM 维度八项全空（§1）。
4. **§1 当时还把这件事低估了一档**（Step 5 才发现，补在这里作为设计动因）。§1 有一行"意图分类当时模型说了什么 → 丢弃"，我当时把它归类成**排障看不见**——一个可观测性问题。它同时是**功能问题**：重建工具往返时 `content` 被硬写成 `None`（`app/core/llm.py:138`），所以下一轮模型看见的自己是个"没说过任何话、直接点了工具名"的自己。差别在于：前者只让人查案麻烦，后者影响的是推理连续性。**事件层加 `assistant_content` 字段因此不只是给前端显示，也是将来把这句话还给模型的前提**——这条直接抬高了实施优先级，也是 Step 5 §2 只推荐"先进事件、暂不进 State"的依据。

---

## 6. 用户视图 vs 审计视图（与 N-6、R1 一起解）

| 消费者 | 读什么 | 是否进 LLM 上下文 |
|---|---|---|
| 前端/用户（流式） | `run_finished.outcome` + `node_finished` + `observations` | — |
| `analysis` 节点 | `observations` + `errors`（现状不变，全量） | 是 |
| 排障人员 | `events` 全量 + `tool_inputs.result` | 否 |
| 上下文预算监控 | `llm_call.prompt_tokens`、`tool_executed.result_bytes` | 否 |

关键约束：**事件流永不参与 LLM 上下文构造**。这条同时解决两个问题——

- **N-6**：将来为 R1 截断 `observations` 时，`analysis` 仍读全量 state，不会因截断丢审计细节；
- **R1**：事件是 state 之外的旁支，加事件**不会**让发给模型的上下文变大一点。这一点很重要，否则"为了可观测性"反而加速了上下文膨胀。

这两条只解决"别把上下文变大"，**不解决"已有的重放本来就在变大"**。后者由 [streaming-design.md](streaming-design.md) §4 接手（两条视图 + 回喂压缩），且实施必须晚于本文 §4 的 TraceStore 落地——压缩只有在"全量另有去处"时才安全。

---

## 7. 什么时候实施：触发条件，不是日历

**满足任一即实施。都不成立时可以先不做，但要说清楚不做的代价是什么：它不是零，而是"未来归因时的返工"。** 具体是三笔：① 事件字段一旦有真实读者再改，要同时改生成方和消费方；② 到那时已经没有历史数据可回看，最早的故障永远查不清；③ 缺事件层的这段时间里，每次临时数调用（§5 第 2 条那种）都是写完即扔的一次性代码。**结论：可以推迟，不等于消失。**

| 触发 | 为什么这时必须做 | 实施到哪一步 |
|---|---|---|
| **T1 开始做流式**（Step 5 之后第一件事） | 前端要显示"过程"，若没有事件层，前端只能从 state 反推阶段——那是把可观测性做进 UI 层，之后每加一个节点都要改前端 | 内存 collector + `node_finished`/`llm_call`/`run_finished`。推送形态与"哪条流先做"见 [streaming-design.md](streaming-design.md) §1 |
| **T2 接 HTTP 端点** | 并发后没有 `run_id` 就无法把日志和某个请求对上 | 加 `run_id` + JSON line 落盘 |
| **T3 第一次"线上答错但复现不了"** | 需要 `intent` 节点的模型原始输出与 `finish_reason` 才能判断是分类错还是被截断 | 补 `llm_call.finish_reason` 与原始输出留存策略 |
| **T4 R1 任一门槛被越过**（单结果 >2KB / 工具 >6 / 轮数 >8 / 打开 parallel） | 截断策略需要 `prompt_tokens` 与 `result_bytes` 才有依据，否则只能凭感觉设阈值 | 补 token 与字节指标；压缩算法本身见 [streaming-design.md](streaming-design.md) §4 |

**触发状态（2026-10-27）**：T1 已在 Day 19 触发（节点流 SSE，见 [streaming-design.md](streaming-design.md) §8）；T4 已因工具数 8 > 6 触发（Day 18 起），回喂压缩登记 Day 20。T2/T3 的既有实现保持不变。
| **T5 引入写操作 Tool 或 HITL** | 人工确认闭环需要"谁在什么时候批准了什么"的不可变记录，那是审计而非调试 | 讨论是否落 PostgreSQL |

**反向条件（明确不做的理由）**：当前只有 3 个只读工具、无端点、无并发、242 条测试全绿且能覆盖行为回归。在这个状态下做事件层，得到的是一个只有测试在读的内存 list——那才是真的无价值代码。

这条只在 T1–T5 都不成立时成立。要注意 Step 5 是流式**预设计**、不写代码，所以它本身不触发 T1；真正触发 T1 的是"开始把流式做出来"那一天。在此之前"暂时不做"是正当决定，但它一直是欠账，不是免除。

---

## 8. 本设计刻意不回答的问题

- 事件保留多久、采样率多少（等 T2 有真实流量再定，现在定是猜）。
- 是否接 OpenTelemetry（先确认它能否映射到 LangGraph 的 node/edge 模型，别为"标准"引入一层抽象）。
- `usage` 到 `cost` 的换算（价格表会过时，且当前无任何计费消费者）。
- 事件与 LangGraph checkpointer 的关系（Phase 7/8 的 checkpoint 是"可恢复状态"，与"可观测记录"形状不同，先不合并）。

---

## 9. 两条通用原则（Day 8 后半程教出来的，不是前置假设）

### 9.1 无观测就没有评估

本文不是"另一份更重要的文档"，它是 Step 4 的**前提**：没有读数，评估就无从取值。这件事在 Day 8 连着撞了三次，形态还不一样：

| 想评的东西 | 卡在哪 |
|---|---|
| `content` 回喂给模型到底有没有用（streaming §2 的 B 案） | `content` 既没落盘也没进事件——**实验连输入都取不到**。所以顺序只能是"先实施 A（进事件），才谈得上证明 B" |
| 单次模型调用的耗时量级 | `latency_ms` 产出了但零消费者，评测只能用整轮 wall-clock 代替，那里面混着查库时间 |
| 最终回答有没有编数字 | 回答只存在于终端输出，`tail` 一截就永久丢了（而且重跑要再花调用数）。第三轮才补上 `answer_excerpt` 列 |

**规则**：排期评估之前先问"这个量的读数落在哪里"。落不下来的评估不要排期，先排观测——否则跑完只剩一堆"当时没记"。

### 9.2 每个产出必须有明确的消费者

CSV 的每一列、State 的每个字段、函数返回的每个新字段，都要能回答一句话：**谁会读它，读了做什么决定。** 答不上来的只有两个去处：删掉，或者补上消费者。**不许以"以后可能有用"为理由留着**——`latency_ms` 就是这个理由造出来的，它带着"Step 2 的产出"的名义活了两天、零个读者。

操作化做法：**跑真机之前逐列过一遍**。Day 8 第三轮第一次做，查出：

- `errors_count` → 换成 `errors_excerpt`。计数这一列我一次都没读，而 FAIL 的成因全在错误文本里。这和"答案被 tail 截掉"是同一个陷阱的两种形态：有个数字，没有那条信息。
- `latency_ms` → 保留，但读者限定为"量级"，明确不能用于模型耗时归因（列注释与 README 都写了）。

**第三轮的顺序是错的**（审计发生在跑完之后），所以第四轮把它从"下次注意"改成了代码：`evals/runner.py` 里的 `COLUMN_CONSUMERS`（每列一行读者）+ `audit_columns()`，既能单独 `--audit-columns` 跑，也是 `--self-check` 的一部分。四条检查：列必须有消费者、消费者表不许有幽灵条目、`score_case` 产出的键必须都进 CSV、每列都得有样本产出过读数。**第三条当场抓到东西**：`category` 一直在产出、一直不进 CSV——于是"按类别看趋势"这个动作根本做不了，而这一列此前在报告里被我口算替代。它现在是第 2 列，CSV 共 19 列。

审计自己也过了变异测试（加一个没消费者的列 / 删一条读者声明 / 塞一个不进 CSV 的产出键，三种都报）——见 §9.3。

**这条原则已经独立命中三次，这是它可信的原因**：① `latency_ms` 有产出无读者；② 最终回答在终端里被 `tail` 截掉，等于没发生；③ Day 4 留下的 `SYSTEM_PROMPT` 零消费者（`INTENT_/TOOL_/ANALYSIS_` 三个专用提示词早已各自接管它那段职责）。第三条的处置是**删除**并把理由写进 `app/agent/prompts.py` 的模块 docstring——留着没人读的副本，只会诱使将来有人不经决定就把它接回去。

### 9.3 顺带一条：测试要证明自己能咬人

Day 8 第二轮起把**变异测试**固定下来：写完一批"必须判失败"的反例，就人为关掉对应那条判定重跑一次，看它是不是立刻报警。第二轮的结果是关掉越权检查立刻报 `G4`、再关掉空回答检查接着报 `G5`——每条反例咬的都是它自己那条规则。"自检通过"本身不说明任何事，**"关掉规则后自检失败"才说明**。

第四轮补了一个更狠的用例，因为这条原则最容易被自己用虚：G9 的契约是"**猜对编号也算 FAIL**"，所以除了正例，反例必须是**答案完全正确、过程违规**的那一条；并且验证"把契约检查关掉 → 它就变 PASS"。否则这条契约锁住的还是结果，不是行为——而"锁行为"正是它存在的唯一理由。

---

## 10. Day 15 实现回写（中等事件模型）

### 10.1 决策变更

Day 8 的方案 B 是"内存 collector → JSON line → 只在真实合规要求后上 PostgreSQL"；Day 15 的裁定把它改为**直接使用自定义 PostgreSQL 两张表**（复用现有 PG、零新依赖），因为已有 HTTP 端点与 HITL，需要跨请求查询。`langgraph` 1.2.15 没有 `TraceStore`，不引入新包。

### 10.2 实际事件模型

- `AgentRun`：`run_id / thread_id / status / started_at / ended_at / final_answer / errors_count / errors_excerpt / tool_round`。
- `AgentEvent`：`run_id / seq / type / node / round / tool / call_id / status / latency_ms / prompt_tokens / completion_tokens / finish_reason / result_bytes / payload / created_at`。

**已实现的事件类型**：`llm_call`、`tool_requested`、`tool_gated`、`tool_executed`。§2 的完整 8 类里，`run_started` / `node_finished` / `route_decision` / 审批事件本轮没有实现——run 的生命周期由 `AgentRun.status` 表达，审批结果仍只在状态与 pending 响应里（G-2 未闭）。

### 10.3 存储、打点与端点

- 迁移：`alembic/versions/d8b1f3a72c40_add_agent_run_tables.py`，`down_revision = c7a4e2f91b03`；`agent_runs` + `agent_events`，事件 `(run_id, seq)` 唯一、`run_id` 外键级联删除。
- 收集：`app/observability/trace_store.py` 的 `TraceEvent/TraceStore/InMemoryTrace/current_trace/use_trace`；节点只 `record()`，不写库。
- 打点：intent/analysis/executor/proposal 的 `llm_call`；executor 的 `tool_requested` / `tool_gated` / `tool_executed`；D-3 proposal 的 `tool_gated` 带 `payload.source="proposal"`；执行批准调用时 `tool_executed` 带 `node="execute_approved"`。
- 写入：`app/api/routes/agent.py` 在每次真实图调用后，用图对象上的 `_smartops_observability_factory` 把 run + 事件交给 `observability_service.record_run`；没有该属性的 fake/测试图完全跳过。记录异常 **fail-open**，不改变响应。
- 查询：
  - `GET /api/v1/agent/threads/{thread_id}/runs`（列表，分页）
  - `GET /api/v1/agent/runs/{run_id}`（详情 + 按 seq 升序的事件流）
- run 语义：一次 `ainvoke` 一条 run；HITL pending 记 `paused`，resume 是另一条 `ok/failed`，用 `thread_id` 关联；`run_id` 不回显到 chat 响应，客户端用列表端点发现。

### 10.4 已知边界

- `prompt_tokens/completion_tokens` 在桩客户端下为 `None`（桩没有 usage）；真实端点是否返回 usage 需真机验证。
- 无鉴权：持有 `thread_id` 即可查该会话的 run/事件（G-1）；无保留策略/采样（§8 未定）；无审批事件（G-2）；完整 8 类事件未全做。
- 记录失败只会丢观测，不会让 chat/confirm/cancel 失败；这是刻意的 fail-open。
