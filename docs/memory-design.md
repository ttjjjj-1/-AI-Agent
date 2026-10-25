# Agent 记忆设计（Day 9 Step 3）

> **Day 16 M-9 更新**：生产 checkpointer 已从 `MemorySaver` 切换为 `AsyncPostgresSaver`
> （官方 `langgraph-checkpoint-postgres`）；测试默认仍 `MemorySaver`。下文 §2 的
> “进程内足够 / 持久化等 T2”是 Day 9 时点，现行方案见
> [docs/postgres-checkpointer-design.md](postgres-checkpointer-design.md)。

**状态：设计，零代码改动。** 本文只锁定决策与契约，实施另开步骤（含逐条差异核验清单，见 §7）。实施日**改前基线：253 passed**——本文不写"零改动"型预测，只写"改后按 §7 清单逐条核对"。

范围约束：不动 `AgentState`（本步只设计）、不写实现、不引入新后端、不接 HTTP 端点。

配套文档：[docs/observability-design.md](observability-design.md)（Day 8 Step 3，记录什么）、[docs/streaming-design.md](streaming-design.md)（Day 8 Step 5，怎么送出去）。**双向引用是刻意的**：本文对前者的 §4/§8 给出逐行修订方案（§6），并把后者 §2 的 R5 与本文缺口 2 归为同一类问题（§4.5）。

---

## 1. 载体结论：三案与选择

多轮对话的"轮"来自 B 路线（Step 0 定）：脚本级、调用方持有 `thread_id`。本轮要决定的是**跨轮状态存在哪**。三案各自给结论：

| 案 | 一句话 | 结论 |
|---|---|---|
| 1 Store | 状态不带跨轮内容，记忆放 LangGraph Store（`InMemoryStore`） | **不选**。Phase 8 的 `interrupt()`/`Command(resume=...)` 依赖 checkpointer（Step 1 实测：无 checkpointer 时 resume 直接 RuntimeError）——checkpoint 迟早要上，Store 再叠上去就是第二套状态系统：内容绕开了 State 断言与评测、每个消费者要经 runtime 注入、跨线程可见性今天没有需求（那是 Redis 和 Phase 7 的场景，M-9）。留它给真正的跨会话场景。 |
| 2 checkpoint，不加字段 | 记忆 = 现有 4 个审计列表的继承 | **不选**。它会把 Step 2 的两条缺口直接变成产品行为：第二轮模型**看得到**上一轮的原始工具记录（污染），却**看不到**上一轮的问题和回答（`user_input`/`final_answer` 每轮被覆盖）。"记得你的工具调用、不记得你的问题"不是记忆，是事故。而且缺口 1 的修法本身绕不开新增字段（边界标识得有地方落）——"不加字段"在第一次接触缺口时就散架。 |
| 3 checkpoint，加字段 | 显式记忆字段 + 回合边界字段，都在 State、随 checkpoint 走 | **选**。记忆从此有契约：字段级可断言、可守卫、消费方逐个点名（§2）；缺口 1/2 共用同一个修法（§4）；Phase 8 复用同一载体，不用二次迁移。 |

**为什么"加字段"这次是对的**——与 §9.2"每个产出必须有消费者"不矛盾：这次每个新字段在落地前就有了具名消费者（下表），不是"以后可能有用"。而且引用的记忆维度是 Step 0 那句话的兑现：**Memory 不是给某个字段加跨轮语义，是第一次引入跨轮这个维度本身**——显式字段就是这个维度本身。

---

## 2. 字段设计

### 2.1 `history`（新）——唯一的 Memory 字段

| 项 | 内容 |
|---|---|
| 类型 | `Annotated[list[dict], operator.add]`（reducer 风格，**只返回增量**） |
| 条目契约 | `HISTORY_ENTRY_KEYS = ("user_input", "final_answer", "history_status")`，照 `TOOL_INPUT_KEYS` 先例做成常量并在 docstring 与实现间互锁（N-2 的教训）。`history_status` 取 `"ok"` / `"failed"`。**Day 11 更正**：第三键由 `status` 更名为 `history_status`——与 HTTP 响应的 `answer_status` 区分（相邻判据不同名，见 [http-endpoint-design.md](http-endpoint-design.md) §Q6 裁定 B） |
| 写入方 | 新节点 **`turn_end`**（`analysis` 之后、`END` 之前），一处写入、无条件追加。不选"让 analysis 写"：analysis 有三个返回点，三处写同一件事正是 Step 2 案 C 被否的那类静默隐患。**失败路径是有意入册的**：analysis 三条路径都写 `final_answer` 且都不抛（LLM 异常被它自己接住），所以只要 run 走到 analysis 返回，`turn_end` 必执行——"analysis 失败也进历史"是零 app 改动，只需验证（见 §7） |
| `history_status` 判定 | `"failed"` = 本轮 **errors 切片**非空（`this_turn(state, "errors")`）——**必须读切片**：读全量的话，上一轮的 error 会把后面每一轮都标成 failed。语义是"本轮出现过失败记录"，**包含恢复过的失败轮**（如参数被拒后重试成功）——Day 7 D-1 思路的直接兑现：连恢复过的失败也该被下一轮看见。提示词渲染时解释为"本轮出现过失败记录"，不渲染成"回答不可用" |
| 消费者 1 | `intent_node`：把最近 N 轮的 Q/A 进提示词——"它现在怎么样"这类指代消解的**唯一**信息来源 |
| 消费者 2 | `analysis_node`：同窗口进提示词，支撑"对比上次"式回答 |
| 窗口 | N = 5，写成一个具名常量（单点可调）。**校准用触发条件，不写日期**：出现被窗口裁剪的证据时校准——① 模型重复问已问过的问题、或引用被裁掉的旧轮；② history 长度开始影响 latency/token（此证据需要观测层，同 observability §7 的触发式逻辑）。**窗口在消费侧裁，字段本身不裁**：字段全量 = 审计，提示词视图截断 = 与 observability §6"用户视图 vs 审计视图"同一原则 |
| 单轮影响 | 单轮跑完 history 恰 1 条；提示词窗口在单轮时为 0 条 → **单轮行为不变** |

**单列纪律（约定的边界，不是实现细节）：任何"本轮是否/曾出现失败"的判定，一律读切片（`this_turn(state, "errors")`）；全量 errors 只允许出现在两个地方——审计读取，以及"先读旧值、再追加"的写路径（`_restated`）。** 判定的对象是"本轮"，全量的语义是"至今"——两者混用会把上一轮的失败永久刻进后面每一轮。这条与 §4.1 的两条缺口同源：都归到"哪些记录属于本轮"这一个问题上。history_status 判定只是它的第一个实例，不是唯一一个。

reducer 风格不是偏好：M-4 已实测"加了 reducer 还返回全量 = 记录静默变两倍"。`turn_end` 只返回 `[entry]`，且实施日要有一条"两轮之后恰好 2 条"的集成测试咬住它。

### 2.2 `turn_boundaries`（新）——回合边界字段

| 项 | 内容 |
|---|---|
| 类型 | `dict[str, int]`，键**恰好**为 `{"tool_inputs", "observations", "errors"}` |
| 语义 | 每个累积列表"本轮的记录从第几条开始"的索引；由 `turn_start` 每轮**重算**（值 = 各列表当时的 `len`），绝不拿来当旧值用 |
| 写入方 | 只有 `turn_start`（守卫：AST 检查全仓只有它写这个键） |
| 消费者 | 见 §4.2——executor 重建、路由谓词、闸门 subject、analysis 读取、**turn_end 的失败判定**，全部经统一读取助手 `this_turn(state, key)`（Day 11 起公开于 `app/agent/state.py`） |
| 单轮影响 | 全新一轮三个边界都是 0 → 切片等于全量 → **单轮行为不变** |

### 2.3 每次运行的图新增一个节点

`START → turn_start → intent → … → analysis → turn_end → END`。`turn_end` 与 `turn_start` 对称：每轮一头一尾各一个单点。它只做一件事：把 `user_input`、`final_answer` 与本轮失败标记一起入册——不过滤、不拦截。`analysis` 三条路径都必写 `final_answer` 且都不抛，所以 analysis 失败也必入册（带 `history_status="failed"`，规则见 §2.1）。

---

## 3. 字段级划分：Memory vs 事件

轴（Day 9 开场定）：**影响未来行为 = Memory；只影响事后观察 = 事件。**

| 字段 | 类别 | 判定依据 | 跨轮语义 |
|---|---|---|---|
| `user_input` | 输入（每轮重写） | 本轮一切读取的因；**其历史值由 history 承载** | 调用方每轮传新值 |
| `intent` / `device_id` / `plan` / `risk_level` / `tool_round` | 行为（单轮） | 决定路由、授权、上限 | 每轮重置（Step 2 已实现） |
| `tool_inputs` / `observations` / `errors` | **审计 + 本轮工作记忆** | 本轮喂 executor/analysis 的是"工作记忆"，跨轮降级为纯事件 | 边界切片供给，全量只留审计 |
| `tool_calls` | 审计 | 今日无任何提示词消费者 | 不切片（YAGNI；出现消费者再加） |
| `final_answer` | 输出（每轮重写） | 历史值由 history 承载 | analysis 三条路径必写 |
| `history`（新） | **Memory** | 唯二消费者（intent/analysis）都在"用过去影响未来" | reducer 累积 |
| `turn_boundaries`（新） | 机器读数 | 影响**本轮**行为（切片边界），不含过去内容 | 每轮重算 |

一句话原则（实施日写进代码注释）：**喂给模型的每一条跨轮内容，必须来自显式入册的 `history`，或本回合的切片；全量累积列表只留审计与事后读取。** 这条规则同时是缺口 1、2 的修法纲领。

---

## 4. 缺口 1、2 的修法：回合边界一把刀

### 4.1 缺口回顾

- **缺口 1（轮号撞车）**：`_acted_in_round` 用"round 号相等"认领本轮记录，继承的旧记录轮号与新轮号重叠 → 第二轮最多空转烧 4 次 executor，无报错。
- **缺口 2（意外喂历史）**：`_turns_from_state` 把旧 `tool_inputs` 全量回喂给模型。

### 4.2 对预给方向的评估：**方向成立，补三点修正**

你预给的方向（turn_start 记起点索引，判"index >= 起点"而不是"round 号相等"）**论证成立**：round 号是"轮内计数器"，拿它当"记录归属哪个回合"的身份标识，两件事共用一个字段才生的病；起点索引是直接身份。修正三点：

1. **一把边界变三把。** 扫描消费者时发现同类污染不止 `tool_inputs`：`analysis` 读全量 `observations`/`errors`——第二轮回答里会混进第一轮的工具结果与失败说明；`confirm_gate` 的 subject 取全量 BLOCKED 条目——第二轮触闸时会把旧条目列进来。这是 Step 2 报缺口 2 时**漏掉的同类两处**，按同一把刀一起切。所以边界是三个列表各一条，合并为一个 dict 字段 `turn_boundaries`。
2. **`tool_round` 照旧清零，边界不替代它。** 它继续当 `MAX_TOOL_ROUNDS` 与停滞判定的轮内计数器；边界只回答"哪些记录属于本轮"。两者职责不同、都要在场。
3. **切片在读取侧统一收口。** 新增读取助手 `this_turn(state, key)` 返回切片；`_acted_in_round` / `_executed_in_round` / `_stalled_at` 的轮内算术**不变**（切片内轮号从 1 起，语义自洽），只是喂进去的 entries 换成切片。

### 4.3 为什么不干脆"turn_start 清空 tool_inputs"

observability §1 的结论原文："`tool_inputs` 是一份不错的工具审计表"。清空 = 用毁审计换正确性。边界方案两头都保住：**全量列表 = 审计（事后可查、评测可取），切片 = 模型视图（本轮干净）**。这也是 §3 原则的直接兑现。

### 4.4 边界法的失败模式与守卫（实施日清单）

| 失败模式 | 守卫 |
|---|---|
| 有人在 executor 之外往 `tool_inputs` 里写（顺序/归属不变量被破坏） | AST 守卫：全仓写 `tool_inputs` 的节点只有 executor（照 N-4 守卫的先例） |
| 边界值本身失真（超出列表长度、负数、跨轮倒退） | 单元断言：`0 <= b <= len(list)`，且逐轮单调不减 |
| 旧 checkpoint 缺 `turn_boundaries` 键（升级前的 thread） | `turn_start` 每轮**先写后读**，第一个节点的写入就把缺键补齐；实施日验证 |
| 将来若做记忆裁剪（丢掉列表头部），索引会失效 | **已知约束，记录在此**：届时要么同步骤调整边界，要么迁移成"每条记录自带回合号"（代价是 `TOOL_INPUT_KEYS` 契约变更——比索引贵，但抗裁剪）。今天选索引；出现裁剪需求再付这笔账 |
| Phase 8 resume 不经过 `turn_start` | 这是对的情形：resume 续的是同一轮，继承的边界恰好正确。写入本文免得被后来者当 bug"修" |

### 4.5 缺口 2 与 streaming-design §2 的 R5 是同一类

- R5：模型自己说过的 `content` 被丢掉——**少喂**了一句已发生的话。
- 缺口 2：上一轮的原始工具记录被塞进来——**多喂**了没发生在本轮的事。
- 同一个原则：**上下文重建必须忠实于"本回合已发生的事"**，不多不少。修法各自独立（R5 走事件层补字段，缺口 2 走边界切片），但归类、排期、验收要一起看——已在 streaming-design.md 的对照表里互链。

### 4.6 收口的范围与保证（Step 4 实现日补记）

> **失效边界（先读这条——它说的是"哪里守卫帮不了你"）：** 守卫的扫描面是 `app/agent/`。
> `AgentState` 今天只在 agent/ 下被消费（API 层尚不跑图）；**将来若别的包直接读这三个列表
> 或 `history`，这条守卫够不着。** 到那天把扫描面扩过去，而不是默认它永远成立。

问题：收口是全部还是部分？答案分三层——

1. **扫描面是整个目录，不是消费者白名单。** AST 守卫扫 `app/agent/` 下全部模块：任何函数对三个切片列表做字面量直读（`state.get("observations")` / `state["errors"]`）都会红。今日 `app/` 内直读为零——`_restated` / `this_turn` / `turn_start_index` 都用变量键，天然不在命中里；新消费者只要写在这个目录，不需要有人"记得来登记"。
2. **豁免是设计的一部分，不是漏的**：审计读取（评测 CSV、测试断言、将来的事件层）允许读全量——§2.1 单列纪律的原话就是"全量只允许出现在审计读取与写路径"。
3. **history 同受此纪律（第二次应用）**：只许 `_history_window` 直读，同款 AST 守卫 + 变异证明；intent 与 analysis 共用这一个函数、同一个 `MEMORY_WINDOW` 常量——没有第二处切片，窗口不会漂移。

---

## 5. 载体细节

- **checkpointer 选 `MemorySaver`（进程内）**：今天要的是脚本级多轮（B 路线），进程内足够；持久化后端（sqlite/postgres）等 T2（接 HTTP）再谈，Redis 继续按 M-9 押后——**同一天不引入第二个新后端**这条纪律不变。
- **不给 `build_agent_graph` 的 checkpointer 参数设默认值**。实测语义：编译时挂了 checkpointer 再不带 `thread_id` 调用会直接报错——默认值会让 32 处现有调用点（`test_agent_graph.py` 12、`test_tool_calling.py` 18、`test_tool_message_reconstruction.py` 2）从"不必改"变成"必须改"，且**默认值等于静默改变调用语义**。与 `session_factory` 必填同一条理由（Day 6 决定）。
- **调用方形状**（第二轮的完整代码就这么多）：

```python
graph = build_agent_graph(llm=..., session_factory=..., checkpointer=MemorySaver())
first  = await graph.ainvoke(new_agent_state("3 号机现在怎么样"), config={"configurable": {"thread_id": tid}})
second = await graph.ainvoke({"user_input": "那它温度正常吗"}, config={"configurable": {"thread_id": tid}})
```

第二轮只传 `user_input` 一个键：5 个行为字段由 `turn_start` 归零、边界由它重算、审计列表与 history 从 checkpoint 继承。**"让第二轮能跑"在这里才算真正兑现**——Step 2 只兑现了一半（路由不被带偏），另一半（记录不被误认领）由边界补上。

- 与 `AGENTS.md` §9 的对应：checkpointing 管 Agent state（本步）；Redis 管 session/短期记忆（押后）。

**已知约束（现在不修，只标边界）：同一 thread_id 串行。** `turn_boundaries`"每轮重算"的正确性依赖同一 thread 上两轮不交叠——Phase 8 接 HTTP 后，同 `thread_id` 并发两次 `ainvoke` 会交错覆盖同一份 checkpoint，列表与边界可能错配。今天的调用方是脚本，天然串行，约束不成立；缓解方向（后续版本）：会话级互斥，或 HTTP 层保证同 thread 串行化。

**已知约束（现在不修，只标边界）：history 无界增长。** `history` 随轮数线性增长、checkpoint 存全量——这是 R1（上下文重放膨胀，见 [streaming-design.md](streaming-design.md) §4）在 **checkpoint 层**的变种：R1 膨胀的是发给模型的提示词，这条膨胀的是每份存档本身。消费侧已裁（N=5 窗口），存储层没有。**触发条件（不写日期）：当 checkpoint 存储开始成为问题（大小 / 写入延迟）时，引入归档或截断。** 具体形式（截断旧条目 / 迁 Store / 归档文件）暂不选——先钉触发条件，证据出现再决策。

---

## 6. 对 observability-design.md 的修订方案（§4 / §8，逐行）

> 以下为**方案**，实施在本设计获批后的文档同步步骤执行，不在本步落笔。行号按当前文件。

### 6.1 §4 内三处

1. **第 92 行**，调用点数漂移：
   - 原文：`` `build_agent_graph(` 在测试里有 **30 处调用**（`test_agent_graph.py` 10、`test_tool_calling.py` 18、`test_tool_message_reconstruction.py` 2）``
   - 改为：`` `build_agent_graph(` 在测试里有 **32 处调用**（`test_agent_graph.py` 12、`test_tool_calling.py` 18、`test_tool_message_reconstruction.py` 2）``
2. **第 101 行**，推荐的"决定性理由"改判：
   - 原文：`**B**，且 trace 带默认值。决定性理由只有一条：**B 不碰 State schema，A 碰**。而 State schema 是本项目改动代价最高的东西（牵动三个测试文件、TOOL_INPUT_KEYS 那类契约、README 多处描述）。`
   - 改为：`**B**，且 trace 带默认值。决定性理由在 Day 9 Step 3 已改判：不再是"碰不碰 State"——Step 3 之后 State 必然要被碰（记忆字段就是本次新增），旧理由作废。改判后的理由只有一条：**职责分离**。State 的职责已定为"承载影响未来行为的内容"（Memory 与本轮行为字段，见 memory-design.md §3）；事件流按定义只影响事后观察、永不进 LLM 上下文（§6）。把 events 塞进 State，等于让一份 append-only 的观察流跟着 checkpointer 跨轮累积，既无恢复价值、又污染 Memory/Event 的切分。`
3. **第 84 行之后**，A 案代价清单追加第 5 条：
   - 新增：`5. **（Day 9 Step 3 追加）与 checkpoint 的相互作用**：多轮开启后 events 会随 checkpoint 逐轮累积进每份存档——它既不是"可恢复状态"（resume 时没人重放事件），也不受 turn_start/边界机制的约束，纯粹是膨胀。选 A 就得再发明一套"事件不进 checkpoint"的机制；B 从设计上就没有这个问题。`
4. **第 112 行之后**（"后端选什么"表后、"---"前），追加小节（同时回答原 §8 最后一问）：

```markdown
### 与 checkpointer 的关系（Day 9 Step 3 追加，原 §8 的问题在此关闭）

| | checkpoint | TraceStore |
|---|---|---|
| 装什么 | 可恢复状态：State 全量（含 Memory 字段 `history`、边界 `turn_boundaries`） | 可观测记录：事件流 |
| 生命周期 | 跟 thread 走，跨轮、跨 ainvoke；Phase 8 的 `interrupt()`/`Command(resume)` 依赖它 | 跟 run 走，append-only、短生命周期 |
| 进 LLM 上下文 | 其中的记忆字段会（有窗口） | 永不（§6） |
| 关系 | **不合并**。唯一交点是排障时的并查键：`run_id`（事件）与 `thread_id`（checkpoint），谁都不存对方的副本 | |

设计细节见 [memory-design.md](memory-design.md)（Day 9 Step 3）。
```

### 6.2 §8 一处

- **第 166 行**，从"刻意不回答"名单移出：
  - 原文：`- 事件与 LangGraph checkpointer 的关系（Phase 7/8 的 checkpoint 是"可恢复状态"，与"可观测记录"形状不同，先不合并）。`
  - 改为：`- ~~事件与 LangGraph checkpointer 的关系~~ **（Day 9 Step 3 已关闭）**：checkpoint 承载"可恢复状态"（含 Memory 字段），事件流保持 State 之外，两者不合并——结论见 §4 末尾新增小节与 [memory-design.md](memory-design.md)。`

### 6.3 连带项（超出你点名的 §4/§8，单列供裁）

| 行号 | 现状 | 为什么会被 Step 3 漂掉 | 建议 |
|---|---|---|---|
| §6 第 130 行 | `analysis` 节点读 `observations` + `errors`（**现状不变，全量**） | 实施后 analysis 读"本轮切片 + history 窗口"，不再全量 | 实施日（Step 4）与代码同 commit 改 |
| §1 第 13 行 | "11 个字段里……" | 字段数将变成 13 | 建议给 §1 加日期戳（"Day 8 实测"），把快照定性，后续不再追改 |
| §7 第 155 行 | "242 条测试全绿" | 当前已是 253 | 下一次动这份文档时顺手改（本条与记忆设计无关，纯粹是数字债） |

---

## 7. 实施日差异核验清单（改前基线：253 passed）

实现当天**先跑全量**，把实际差异与下表逐条对照；**清单外的差异先停下报告，不带病解释**。

| # | 预期差异 | 性质 |
|---|---|---|
| 1 | `EXPECTED_EDGES`（test_tool_calling.py:534）：`(analysis, __end__)` 拆成 `(analysis, turn_end)` + `(turn_end, __end__)`。**这是预期内的红**——同一条守卫在 Step 2 已按设计触发过一次（当时补 turn_start 两条边），本次属预列差异，对照本清单更新即可 | 授权接线的机械镜像 |
| 2 | `_TURN_START_FIELDS`（test_state_contract.py）：+ `turn_boundaries` | 守卫按设计红，显式扩容 |
| 3 | `test_no_existing_list_field_has_a_reducer`：`== []` 改为 `== ["history"]`（保留 can-fire 条） | 守卫按设计红——"一个字段一种风格"的显式例外 |
| 4 | `test_state_after_run_contains_only_declared_channels`：**验证项**——该断言是推导式（`set(out) == set(AgentState.__annotations__)`），核对新字段是否被自动纳入 | 验证 |
| 5 | `new_agent_state` docstring "四个 list 每次都必须新建" → 五个 | 文案连带 |

**新增（非差异，是要写的测试）**：

- `history` 两轮（带 checkpointer 桩）后恰好 2 条——咬 M-4 双份；单轮恰好 1 条。
- `history_status` 判定三条：干净轮 = `ok`；analysis 的 LLM 抛异常 → 条目仍入册且 `history_status="failed"`（同时验证"analysis 失败也进历史"零 app 改动的前提）；**两轮切片测试**：首轮带错、次轮干净 → 次轮必须 `ok`（咬住"失败判定读切片"）。
- 边界切片：路由谓词、`_turns_from_state` 重建、analysis 读取、闸门 subject 各自只见本轮。
- `history` 进 intent/analysis 提示词：桩断言上一轮 Q/A 出现、且不超窗口（注意别破坏 `test_intent_prompt_lists_exactly_known_intents` 的 `^- name：` 抽取正则）。
- 守卫：`HISTORY_ENTRY_KEYS` 契约（缺键即炸）；只有 `turn_start` 写 `turn_boundaries`；只有 executor 写 `tool_inputs`。
- 拓扑：`turn_end` 是 `analysis` 的下一跳、`END` 上一跳。

**实施日验证结果（Step 4 收尾补记）**：`MemorySaver` 下第二轮只传 `{"user_input": ...}` 的完整链路——已由跨轮集成测试钉住（`tests/test_memory_turns.py`）。「旧 checkpoint 缺 `history` 键时的 reducer 首写行为」转为下面的**未覆盖项**。

**未覆盖项（明确登记，不做豁免解释）**：「旧 checkpoint 缺 `history` 键时，reducer 首写与 `this_turn` 缺边界兜底的行为」在 `MemorySaver`（进程内）下**不可验证**——升级前的 thread 不可能存在。待持久化后端（sqlite / postgres，observability §7 T2 触发线）引入时，第一件事就是补这条验证。

**差异核验结果（Step 4 实跑）**：§7 清单 5 条全部命中，另加 history 窗口守卫与变异证明各 1 条；**清单外差异仅一条**——`tests/test_agent_foundation.py` 的"state.py 只依赖 typing"守卫按设计红，处置为改名（`test_state_module_imports_are_whitelisted_stdlib`）+ 白名单显式扩到 `{operator, typing}`（保持逐项列举，不泛化成"任何标准库"）。收尾 **269 passed**。

---

## 8. 本文刻意不回答的问题

- 记忆窗口 N=5 的最终取值（校准触发条件见 §2.1——不写日期，写证据）。
- 记忆裁剪/压缩策略（与 §4.4 的索引迁移问题绑定，出现需求再定）。
- HTTP 端点与并发下的 `thread_id` 生成/校验（T2 触发线，属 observability §7）。
- Redis / 跨会话记忆（AGENTS.md §9 的 Redis 分工，Phase 7 后段）。
- LangGraph Store 的引入时机（跨线程共享记忆的场景出现时重评案 1）。
- 跨轮评测的判定单元（M-7：现评测是"一 case 一 run"，跨轮用例的判定形态在 Step 4/5 设计）。
