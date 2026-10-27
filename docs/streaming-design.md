# 流式前置设计（Day 8 Step 5 设计；Day 19 节点流实现回写见 §8）

这份文档只回答三个问题，不写任何实现。它和 [docs/observability-design.md](observability-design.md)（Step 3）是配套的，不是重复的：**Step 3 决定"事件记在哪、记什么"，这份决定"事件怎么送到人眼前、送之前要不要压缩"**。两份文档的分工见 §5 的对照表。

引用是**双向**的：本文按小节指向 Step 3（§1→Step 3 §4、§2→§2/§3/§6、§4→§6/§7-T4），Step 3 那边也已回链本文（§4 推荐、§5 第 4 条、§6 末尾、§7 T1/T4 行）。改任何一份的小节编号，必须同时改另一份——单向引用会随时间漂成两份平行论述。

Day 8 的硬约束照旧：不改 State schema、不动 `get_llm()` 契约、不做流式本体。

**2026-10-27 状态更新**：节点流已按本设计在 Day 19 实现（`POST /api/v1/agent/chat/stream`，`graph.astream(stream_mode="updates")`，见 §8）；token 流仍未接，一次性探针结果见 §8。R1 的触发线已经越过（8 个工具 > 6），回喂压缩登记 Day 20。

---

## 0. 先给名词表（本文只用这几个）

| 词 | 白话 |
|---|---|
| 流式（streaming） | 结果一段一段推给用户，而不是全部算完才给一次 |
| token 流 | 模型每吐一个字就推一次，看到的是"正在打字" |
| 节点流 | 每跑完一步推一次，看到的是"已识别意图 → 已调用工具 → 正在总结" |
| 回喂 | 把上一轮工具结果再发给模型，让它据此决定下一步 |
| R5 / R1 / N-6 | Day 7、Day 8 审计里编号的遗留问题，定义见 §2–§4 |

---

## 1. 流式其实有两条流，本项目现在需要的是第二条

这两个东西常被混着说，但改动量差一个数量级：

| | token 流 | 节点流 |
|---|---|---|
| 用户看到 | 一个字一个字往外冒 | 一行一行进度："已识别意图 → 已查设备 → 正在总结" |
| 必须换客户端吗 | **要**（要 `stream=True`，见 §3） | **不要**（`ainvoke` 换 `astream` 即可） |
| 谁产生 | openai SDK | LangGraph 的图 |
| 对 R1 的影响 | 更大（每轮历史都要重发，见 §4） | 无 |

**实测（本地探针，不联网）**：本环境 LangGraph 1.2.15 的 `astream` 支持 `stream_mode ∈ {values, updates, checkpoints, tasks, debug, messages, custom}`，且 `langgraph.config.get_stream_writer` 存在可用。

这条实测很重要：**`custom` 模式意味着节点内部可以主动往流里推事件**，不需要把事件塞进 State 再让外面反推。它直接支撑了 Step 3 §4 选 B（独立 TraceStore、不碰 State schema）——B 过去有个没说清的疑点："事件不进 State，前端怎么拿到？"答案是走 `custom` 流，不用进 State。**但只解决"实时"这一半**：进程退出之后要回看，还是得靠 Step 3 §4 后端表里的 JSON line 落盘。同一个结论在 Step 3 §4 也写了，两处措辞保持一致。

用户要的是"看见思考过程"，节点流就满足；token 流是外观加成，代价大得多。**所以流式实施日先做节点流，token 流单独再决定。**

**Day 19 实现回写（2026-10-27）**：节点流已落地为 `POST /api/v1/agent/chat/stream`，事件为 `intent / tool / answer / done`，HITL pending 用 `pending_confirmation` 事件；`/chat` 的五项 JSON 契约未改。详见 §8。

---

## 2. 决策一：R5 —— 模型的 `content` 被丢了

### 现状（两处，第二处是这次才发现的）

R5 原来登记在 README 风险表第 525 行，说的是：模型同时返回"要调哪个工具"（`tool_calls`）和"我打算查一下 3 号机"（`content`）时，`content` 被丢掉。核实后它其实是**两个**后果：

1. **给人看的没了**：`ToolCallResult.content` 在 [app/core/llm.py:182](file:///D:/-AI-Agent/app/core/llm.py#L182) 生成，但 executor 只读 `result.tool_calls`（[app/agent/nodes.py:271](file:///D:/-AI-Agent/app/agent/nodes.py#L271)）——生产端有，消费端零。流式展示时这就是第一个缺口：模型本来写了话，我们没往前端送。
2. **给模型看的也没了**：重建历史时 `content` 被硬写成 `None`（[app/core/llm.py:138](file:///D:/-AI-Agent/app/core/llm.py#L138)）。也就是说下一轮模型看到的自己，是个"没说过任何话、直接点了工具名"的自己。第 2 条比第 1 条严重，因为它影响的是模型的推理连续性，而不只是界面。

### 决策问题：`assistant_content` 存 State 还是进 Event？

先说清一件事：**这两选项不是在选"存哪"，是在选"给谁看"**，因为它们的可达范围不同。

| 方案 | 能做到 | 做不到 | 代价 |
|---|---|---|---|
| A：只进 Event（`llm_call` 加 `assistant_content` 字段） | 前端实时看到、排障能看到 | **回喂给模型**——因为重建走 `_turns_from_state`，只读 State | 零 State 改动；Step 3 §4 选 B 之后，事件本来就在 State 外 |
| B：进 State（`tool_inputs` 条目加第 7 把键） | 前端 + 回喂都能做 | — | **撞上 Day 8 硬约束**：`TOOL_INPUT_KEYS` 契约要改，`tests/test_state_contract.py` 里的 `test_state_docstring_lists_exactly_the_real_keys`、`test_executor_entry_matches_declared_contract`、`test_every_branch_records_status_and_result` 三处跟着改；5 个出口分支都得写这个新键，漏一个就是新的 N-2 |

### 决策（本文的结论）

**先做 A，B 延后，且 B 的必要性目前是"未证明"。**

- A 落在 Step 3 的既有设计里，不用新增任何东西：就是 `llm_call` 事件（Step 3 §2 清单第 3 项、§3 字段表第 3 行）多一个字段。字段规则也照旧——事件不进 LLM 上下文（Step 3 §3 规则 3）。
- B 不是"更完整的 A"，它解决的是另一个问题（让模型回看自己说过什么）。而**"回喂模型自己的叙述能提升准确率"这件事，当前没有任何证据**。Day 7 已经吃过一次教训：想当然加东西，最后证明测不到。所以 B 必须等到能做**专门对照实验**那天再判，不能现在拍板。
  - **补一句更正（2026-10-15 第二轮之后写的）**：Step 4 的第二轮是 G-1 闸门探针，它测的是"现实提问下模型会不会去够不存在的工具"，**没有回答 B 的问题**。而且它**不可能**回答——探针里模型到底有没有说过 `content`，我们压根不知道，因为 `content` 正被 R5 这条缺陷丢掉，也没落盘。这里有个循环依赖值得记下来：**想验证"把 content 回喂给模型有没有用"，前提是先把 content 记下来**，也就是 A 必须先落地，B 才可测。所以顺序不是"先证明再实施 A"，而是"实施 A（便宜、零 State 改动）→ 才谈得上证明 B"。
- 实施顺序上这和 §1 的结论正好对齐：**节点流只需要 A；token 流才可能引出 B**。

一句白话：先把模型说的话送到人眼前（便宜、无争议）；要不要把这句话说回给模型自己听（贵、且还没证明有用），等有准确率数字再说。

**Day 19 实施口径（2026-10-27，按当天裁定）**：R5 本次只做“送到人眼前”这一半——`assistant_content` 进入 SSE 的 `intent` / `tool` 事件；它走按请求隔离的旁路收集器（`app/observability/assistant_content.py`），**不进 State、也不改 TraceEvent payload**。这样既完成了用户可见的 R5，又不改变已有持久化事件契约与其精确 payload 守卫。事件层的 `assistant_content` 仍是未做项；将来若要把这句话回喂模型（方案 B），必须先落事件层或另做对照实验。

---

## 3. 决策二：继续 `asyncio.to_thread` 还是换 `AsyncOpenAI`

现状：`get_llm()` 返回**同步** OpenAI 客户端，两个异步函数里各用一次 `asyncio.to_thread` 把阻塞调用挪到线程（[app/core/llm.py:75](file:///D:/-AI-Agent/app/core/llm.py#L75)、[:171](file:///D:/-AI-Agent/app/core/llm.py#L171)）。

| | A：保持同步客户端 + `to_thread` | B：换 `AsyncOpenAI` |
|---|---|---|
| 改动面 | 0 | `get_llm()` 返回类型；`chat` / `chat_with_tools` 去掉 `to_thread` |
| 能做 token 流吗 | 能，但别扭：同步迭代器要一边开线程一边逐块取，等于自己造异步包装 | 原生支持 `async for chunk in stream` |
| 能做节点流吗 | 能，节点流和客户端无关（§1） | 能 |
| 并发收益 | 无（每次调用占一个线程） | 有，但**当前用不上**：Agent 一次 run 是一条串行链，没有并发点 |
| 测试影响 | 0 | 桩客户端的 `create` 要变异步，实测 3 处：`tests/_llm_stub.py:67`、`tests/test_agent_graph.py:400`、`tests/test_tool_calling.py:754`（`_llm_stub.py` 是被大量复用的那个） |
| 超时契约 | 已验证（Step 2 慢服务器） | 要重验一次（`Timeout` 语义应一致，但"应"不是"已"） |
| 回滚难度 | — | 低（改动集中在 `llm.py` 一个文件，调用点签名不变） |

**推荐：现在不换，把 B 绑到"要做 token 流"那一天。** 理由只有一条但很硬：A 已经足够跑节点流，而节点流才是用户真正要的东西（§1）。B 的收益（原生异步迭代）今天兑现不了，成本（重验超时 + 改桩）却是立即发生的——这就是 Day 8 一直在避免的"为还没出现的需求付钱"。

**2026-10-27 补充**：Day 19 的节点流实现**没有换客户端**（仍同步 `OpenAI` + `to_thread`），与本节推荐一致。token 探针已确认 `AsyncOpenAI` 能收到传输层 chunk，但 `glm-4.6v` 的 64 token 被 reasoning 全吃掉、`delta.content` 为空（§8）。换客户端的决定继续留到真正做 token 展示那天。

探针顺手确认过一件事，记在这里省得将来再查：`openai 3.29.0` 里 `AsyncOpenAI.chat` 存在，届时不需要换 SDK。

---

## 4. 决策三：R1 的缓解方案，和 N-6 一起解

> **状态：已实施（Day 20，2026-10-27）。** 按"推荐：B，且 A 作为 B 内部的一条压缩规则"落地：`app/core/llm.py` 的 `_to_tool_messages`（回放唯一出口，比 §4 设想的 `_turns_from_state` 更靠下游一层，覆盖所有 `chat_with_tools()` 调用点）对超过 **2000 字符**的工具结果截到 2000 并追加尾缀 `\n...[结果被截断，原长度 X 字符]`（按字符计）；`analysis` 仍读全量 observations——"B 包住 A"成立，State schema 未动。验收：4 条专项测试 + `test_tool_message_reconstruction` 原 14 条形状测试保持绿 + 全量 539 passed；真机 T3（`search_knowledge` 回放 4.5–9KB，截断真实生效）verdict=1、答案仍含正确测量差值 **49.68**、`rag_measure_hit=True`。

### 现状

每轮把**全部**历史工具结果重发给模型：`_turns_from_state`（[app/agent/nodes.py](file:///D:/-AI-Agent/app/agent/nodes.py)）不加窗口、不筛长度，`tool_inputs` 里每条 `result` 原文照发。Day 7 实测：单条结果 5KB、每轮 2 个调用时，请求体从 11KB 涨到 41KB。

### 为什么流式会立刻把这件事推到面前

这是本设计的**关键洞察**：R1 目前的门槛是"单结果 >2KB / 工具 >6 个 / 轮数 >8 / 打开 parallel"（README 风险表第 520 行），四个条件现在一个都没满足，所以登记为"低风险、暂缓"。但流式实施日通常同时带来两件事——节点变多（可能要显示更多阶段）、以及开始接真实设备/文档类结果。**门槛是被流式那天顺手越过的，不是等它慢慢长到的。** 所以缓解方案必须和流式同一天决定，不能留到"以后"。

### 三个候选

| | 做法 | 好处 | 坏处 |
|---|---|---|---|
| A：截断 + `truncated` 标记 | 每条 `result` 超 N 字节就切断，并记一个标记 | 简单、立刻见效 | **有 N-6 风险**：`analysis` 节点只读 `observations` + `errors`，一旦在 State 里就地截断，写最终答案时那些细节真的没了，且模型不知道"这里被截过"，会自信地基于半份数据作答 |
| B：**两条视图**：给人和 `analysis` 读全量，回喂给模型的读压缩版 | 只在 `_turns_from_state` 这一条出口做压缩 | 不丢审计（`analysis` 仍拿全量）；压缩规则集中在一处，可测；不动 State schema | 需要定义"压缩版"是什么（截断？摘要？只留 `status`+前 200 字节？） |
| C：RAG 结果走独立通道，不进 `tool_inputs` | 检索类大结果不参与重放 | 治本，但要 State 加新字段 | Phase 5 才有 RAG；现在没有这种结果，提前设计等于猜形状 |

**推荐：B，且 A 作为 B 内部的一条压缩规则，C 延到 Phase 5 并明确写进触发条件。**

B 与 A 不是并列关系：在 B 的框架里，"回喂视图"里的压缩**就是**按 A 那样截断——差别在于全量永远还在，`analysis` 不受牵连。所以真正的答案是"B 包住 A"。

### 这和 Step 3 的关系（不是重复，是同一条规则的两面）

Step 3 §6 已经定了"**事件流永不参与 LLM 上下文构造**"，并写明它同时解决 N-6 与 R1。本节是那条规则的另一半：**光规定"事件不进上下文"只保证不膨胀，不保证已有的重放不膨胀**——所以还需要"回喂走独立压缩出口"这一条。两条合起来才是完整的解法。

因此实施顺序有依赖：**先落 Step 3 的 TraceStore（方案 B），再落本节的压缩回喂**。前者是后者的前提，因为压缩只在"确认全量另有去处"时才安全。

### 什么时候做（沿用 Step 3 §7 的编号，不自建一套）

- **T1（开始做流式）** → 必须同时带上 §2 的方案 A（`assistant_content` 进事件）和本节的 B（回喂压缩）。
- **T4（R1 任一门槛被越过）** → 本节 B 的独立触发线，即使不做流式，越过门槛也要压缩回喂。

**2026-10-27 触发状态**：工具数已是 **8 个（> 6）**，T4 触发线在 Day 18 就已越过；T1 也在 Day 19 触发（节点流已实现）。T1 要求的 §2 方案 A 与本节 B **均已在 Day 19/20 兑现**（A：`assistant_content` 旁路进 SSE；B：`_to_tool_messages` 2000 字符截断，见本节开头的实施状态）。

---

## 5. 两份文档的分工（避免平行论述）

| 问题 | Step 3《可观测性设计》对应小节 | 本文对应小节 | 谁负责实施 |
|---|---|---|---|
| **R5**（`content` 丢失） | §2 事件清单的 `llm_call`、§3 字段表与规则 3、§6 用户视图 | §2：决策 = 先进事件，不进 State | 流式实施日（Step 3 的 TraceStore 落地时顺手加字段） |
| **R1**（上下文重放膨胀） | §4 选 B（事件不进 State，所以不会加重 R1）、§7 T4 触发线 | §4：决策 = 两条视图 + 回喂压缩 | 本文 §4 的实施晚于 Step 3 §4 |
| **N-6**（截断后 `analysis` 丢审计细节） | §6 表：`analysis` 读全量 state、事件不参与上下文 | §4：明确 N-6 由"两条视图"消除，而不是由"给 analysis 加数据"消除 | 与 R1 同一次改动 |

一条硬规则：**新增事件字段一律先在 Step 3 §3 的字段表登记，再来本文讨论怎么送出去。** 反过来（先设计推送、再补记录）会导致推送的东西在审计层没有落点——`latency_ms` 就是前车之鉴：字段有了、消费者为零（Step 3 §1）。

---

## 6. 本步验收自查（Day 8 历史；Day 19 已改代码，见 §8）

- [x] 文档存在
- [x] R5 有明确决策：方案 A 先做（只进事件），方案 B 延后且必要性标为"未证明"
- [x] AsyncOpenAI 有 A/B + 推荐（不换，绑到 token 流那天）
- [x] R1 有 A/B/C + 推荐（B 包住 A），并与 N-6 同解
- [x] 零代码改动：本步只写这一份文档，`app/`、`tests/` 未动

---

## 7. 本文刻意没有回答

- token 流的**逐字节流策略**（每 50ms 推一次还是每块推一次）——前端形态没定之前定了也是猜。
- 压缩版 `result` 的具体形状（截断 / 摘要 / 只留头部字段）——留给 T4 那天，且需要 Step 4 的准确率基线做参照。
- ~~`astream` 的 `messages` 模式能否直接给 token 流用~~ —— **Day 19 结论：不能直接给本项目用**。`messages` 模式挂的是 LangChain 回调（`StreamMessagesHandler(BaseCallbackHandler)`），而本项目节点直接调 openai SDK，不经过 LangChain ChatModel，因此不会产生 token 事件。token 展示要在 `app/core/llm.py` 里自己做流式消费（§8）。
- 前端怎么渲染——Day 8 禁止接 HTTP 端点，流式的对外形态还没决定；Day 19 已有 SSE 端点，但前端仍未接。

---

## 8. Day 19 实现回写（节点流 + token 探针）

### 8.1 节点流已实现

- 端点：`POST /api/v1/agent/chat/stream`，与 `/chat` 并列；`/chat` / `/confirm` / `/cancel` 的 JSON 契约未改。
- 事件源：`graph.astream(stream_mode="updates")`；事件 `intent / tool / answer / done`，HITL pending 为 `pending_confirmation`（流内事件，不发 409）。
- 白名单：`tool` 事件只映射 `node/tool/status/round/call_id`；`intent` 映射 `intent/device_id`；**不转发** `observations` / `tool_inputs` / 完整工具结果。
- `answer` 事件直接复用 `AgentChatResponse`，五项与 `/chat` 同形。
- R5：`assistant_content` 走 `app/observability/assistant_content.py` 的按请求旁路，进入 `intent` / `tool` 事件；不改 State、不改 TraceEvent payload（§2 补充）。
- 断连：生成器 `finally` 里以 `status_override="failed"` 补记 run/events（S-3）；记录失败仍 fail-open。
- 真机证据：真实 uvicorn + 真实模型两次请求，事件分别在 `11.7s / 18.3s / 30.3s` 与 `9.4s / 13.2s / 28.0s` 三批到达；共 6 次 LLM 调用。证据在 `evals/results/day19-sse-*`。
- 测试：`tests/test_api_agent_stream.py` 2 条；全量 534 passed。`/chat` 五项、HITL pending 形状与 TraceEvent 精确 payload 守卫均未改。

### 8.2 token 流探针（一次性，不入仓库）

- 环境：`openai 3.29.0` 的 `AsyncOpenAI`，`glm-4.6v`，`stream=True`，`max_tokens=64`，`max_retries=0`，一次真实调用。
- 传输层：收到 **64 个 chunk**，首块 0.809s、末块 1.810s（跨 1.001s）——**chunk 是逐块到达的**，不是一次性返回。
- 内容层：非空 `delta.content` chunk **0 个**，拼接文本为空；`finish_reason=length`，usage 为 `completion_tokens=64 / reasoning_tokens=63`。`glm-4.6v` 是推理模型，64 token 全被 reasoning 吃掉，还没轮到答案内容。
- 结论：**AsyncOpenAI + stream=True 的传输能力已证明**；“逐字显示答案”还不能直接用它，需要更大 token 预算并处理 `delta.reasoning_content`（或确认该端点是否把 reasoning 单独下发）。这仍是 token 流实施日的独立工作，不影响已落地的节点流。

### 8.3 本次不做的

- R1 回喂压缩：触发线已越过（8 工具 > 6），按裁定单独放 **Day 20**。
- S-13：SSE 无 `Last-Event-ID` / 断线续传；客户端断线重试会重复 LLM 调用与 run，本轮不做。
- token 流本体、前端渲染、逐块推送策略。
