# HTTP 端点设计（Day 11 Step 1）

> **Day 16 M-9 更新**：生产 checkpointer 已从 `MemorySaver` 切换为 `AsyncPostgresSaver`。
> 下文 §4 / §Q7 / §11 的“进程重启 = 记忆全丢 / 多 worker 各持一份 / 合法但不存在（含重启后）→404”
> 是 Day 11 时点；**这些口径已变化**，见 [docs/postgres-checkpointer-design.md](postgres-checkpointer-design.md)。
> M-9 后已写入 checkpoint 的 thread 设计上可在重启后恢复，只有从未写入 checkpoint 的 thread 才 404。

**状态：设计（零代码），2026-10-16；同日 Step 2 已按裁定的清单落地（本文的"请裁定/请重点核"各处已就地更新为最终结论）。** 本文回答发起的八个必答题（Q1–Q8）与两个补充（§0 定位变更、§9 越界提示）。全部结论汇总在 §12。

范围约束：不动 `app/` / `tests/` / `evals/`。本步只产本文档 + README 的 docs 结构块一行。

配套文档：[memory-design.md](memory-design.md)（checkpointer 决策与并发约束）、[observability-design.md](observability-design.md) §7（T2 触发线）、[streaming-design.md](streaming-design.md)（astream 与两条流）。Step 0 的五区枚举（2026-10-16，只读）是本文全部"现状"事实的来源。

---

## 0. 定位变更：`app/` 第一次面对"必填无默认值"（补充 1）

**事实（Step 0 枚举）**：`build_agent_graph` 在 `app/` 内**零调用**（只有 [graph.py:50](../app/agent/graph.py) 的定义），调用方全部在 `tests/`（42 处）与 `evals/`（2 处）。HTTP 端点是**第一处生产调用方**。

**含义**：以前三条"必填/无默认值"纪律（Day 4 `session_factory`、Day 5 `llm`、Day 9 `checkpointer`）约束的都是"构造函数签名"，而消费方全是测试/评测——**生产代码从未需要遵守过它们**。端点落地时，`app/` 必须第一次正面回答："三件依赖从哪来？"

**正面回答（生产代码里怎么遵守）——组合根显式装配**：

| 依赖 | 生产侧来源（组合根显式取） | 测试侧注入 | 若给默认值的后果 |
|---|---|---|---|
| `llm` | `get_llm()`（全项目唯一初始化点，fail-closed） | `StubLLM` | 忘记注入时静默打真模型（烧钱、不可复现） |
| `session_factory` | `app.core.database.async_session`（数据库层全局） | `test_sessionmaker` 夹具 | 静默读写开发库 `smartops` |
| `checkpointer` | 组合根持有的 `MemorySaver` 单例（§4） | 每条 case / 每个用例新建 | 静默改变多轮语义 |

做法有两条硬性要求：

1. **图的唯一生产调用点传满三件**（`build_agent_graph(llm=..., session_factory=..., checkpointer=...)`），签名一个字不改——"无默认值"纪律原样保留；
2. **装配点收在组合根**（HTTP 依赖提供者，§4），不散落在路由函数里。纪律的锚点是"调用点数量可控"（今天 = 1）——**此后每新增一个调用点，都必须回答"三件依赖从哪来"**，这是可以逐次审计的。

**单例 vs 默认值，不矛盾（对称性）**：默认值把"装配责任"藏进函数签名，忘记注入 = 静默用错对象；单例是**被显式装配的共享状态对象**——它按定义就必须唯一（记忆的本体），并在组合根可见。**共享性由单例承担，装配的显式性由"无默认值"承担。** Q4 按发起人倾向（"允许全局单例，但构造函数必须显式传入"）展开，展开后就是这个意思。

---

## Q1. 端点形态：一次性 JSON；流式只留"位"

| 选项 | 形状 | 优 | 劣 |
|---|---|---|---|
| A 一次性 JSON | `ainvoke` 跑完，返回完整结果 | 契约/实现/测试最简；前端用 loading 态即可 | 长任务要等（实测单轮 wall-clock 约 1–10 秒，H1 例外 20.6 秒） |
| B 现在做 SSE 流式 | `astream` 事件 → SSE | 体验好 | 事件映射、连接管理、前端形态、测试复杂度全部要现定；且 [streaming-design.md](streaming-design.md) 的 R5（`content` 缺失）与"两条流"决策尚未实施——同日引入是第二次"两个新东西一起上" |
| C 一次性 + 预留位 | 本步选 A；**在命名与文档上给流式留位**，无代码 | A 的成本 + 未来平滑 | — |

**拟采用：C。** 预留位具体是三件事：

1. 路径命名：本次 `POST /api/v1/agent/chat`，未来流式端点并列新增 `/api/v1/agent/chat/stream`（不改本契约）；
2. 流式端点落地时，其"完成事件"的载荷**与本响应 schema 同形**——客户端升级路径 = 忽略中间事件；
3. 进度类需求（"显示思考过程"）一律导向未来流式端点，**不往本响应加字段**（加 events 会破坏"一次性"契约的干净度）。

流式本体不在本步也不在 Step 2（其触发条件 T1"开始做流式"是独立工作日，见 [streaming-design.md](streaming-design.md)）。

**Day 19 状态更新（2026-10-27）**：预留位已兑现——`POST /api/v1/agent/chat/stream` 已按本节的命名与载荷约定实现（SSE；`answer` 事件 = 本节五项响应）；`/chat` 仍严格是本节定义的一次性 JSON，契约未改。流式事件细节见 [streaming-design.md](streaming-design.md) §8 与 README Day 19 节。

### 响应体 schema（拟定）

```json
{
  "thread_id": "9f1c2ab34d5e4f6a8b7c0d1e2f3a4b5c",
  "answer": "3号机当前状态为故障(fault)，最新温度109.68……",
  "answer_status": "ok",
  "errors": []
}
```

| 字段 | 类型 | 含义与消费者 |
|---|---|---|
| `thread_id` | `str` | 本轮的会话 ID（新会话=服务端生成；续会话=回显）。**消费者：客户端**——下一轮原样带回（Q2 的答案） |
| `answer` | `str \| null` | 本轮 `final_answer`。消费者：人（展示） |
| `answer_status` | `"ok" \| "failed"` | **本轮产物能不能直接用**。判据见 Q6。消费者：客户端选展示路径（成功态/失败态） |
| `errors` | `list[str]` | **本轮切片**的失败说明（§Q6 末）。消费者：人（失败时展示） |

**刻意不返回的**（每个都需要一个消费者才能进——现有消费者为零）：`observations` / `tool_inputs` / `tool_calls` / `history`（内部审计资产，且体积大）；`intent` / `device_id` / `risk_level`（无消费方；且 `risk_level` 的真实消费场景是 Phase 8 的确认闭环，届时随确认接口一起设计）。过程视图属于事件与流式两条线（§9），不在这里加。

---

## Q2. 请求体 schema：`message` + `thread_id`（可选）

```json
{ "message": "3 号机现在健康吗？", "thread_id": null }
```

| 字段 | 约束 | 说明 |
|---|---|---|
| `message` | `str`，必填，1–2000 字符（上限数值 Step 2 定稿） | 上限的目的：防误用、控 token——**不是安全控制**（prompt 边界另有其他机制） |
| `thread_id` | 可选，格式见 Q3 | 见下方契约 |

**契约（一句话）**：**不带 `thread_id` = 开新会话；带 = 续用该会话；响应恒回 `thread_id`。**

"客户端怎么知道下一轮用哪个"的答案就是最后半句：**响应的 `thread_id` 是唯一权威来源，客户端原样带回**。客户端不自造 ID（自造 → 见 Q3 的 404 语义）。

**为什么不允许"带一个新 ID 来创建会话"**（即 provided-but-unknown 即新建）：同一请求无法区分"我想新建这个 ID"与"我想续用一个已消失的会话"，两种意图会被静默合并成一种；且客户端自选 ID 会引入"撞 ID = 两个会话合并"的问题。排除了它，语义才无歧义：**ID 只能由服务端颁发**。

---

## Q3. `thread_id` 语义与校验

**格式**：`^[A-Za-z0-9_-]{1,64}$`（服务端生成用 `uuid4().hex`，32 字符，天然合规；上限 64 兼容手抄/调试用途）。**非法格式 → 422**（沿用"参数非法 = FastAPI 422"的既有约定，与 `page_size=101` 同类）。

**存在性判定**：`await graph.aget_state(cfg).values == {}` ⇔ 该 thread 不存在（Step 0 探针实测：不存在的 thread 返回空 values；跑过一轮的 thread 为 13 个键。备选是直接查 `MemorySaver.get_tuple`，实现细节 Step 2 定）。

**provided-but-unknown → 404**（`Session not found: <id>`，经现有 `NotFoundError` 处理器）。理由两条：

- **不静默**：进程重启（或未来 TTL）导致会话消失时，"404 + 客户端重开新会话"是可见的恢复路径；"未知即新建"会把"记忆丢了"伪装成"新会话"，用户看到的是模型突然失忆而不知道为什么；
- **不实化半状态会话**：如果不做存在性检查、直接以 `{"user_input": ...}` 续轮调用，LangGraph 会为一个未知 thread 建立仅含 `user_input` 的**半状态 checkpoint**——污染存储，且各节点只能靠 `state.get` 的兜底跑完。先检查、再调用（404 时不 invoke）。

客户端恢复路径：收到 404 → 重发一条**不带 `thread_id`** 的请求开新会话。

**跨用户历史读取风险（要求标注，现状无缓解）**：今天**没有鉴权**。任何能访问该端点的调用者，**只要持有或猜到某个 `thread_id`，就能续写该会话并观察到受其历史影响（history 会进 intent/analysis 提示词）的回答**。缓解与边界：

- 服务端生成的 `uuid4` 不可猜——这挡的是"盲猜"，不挡"ID 泄露后使用"；
- **在鉴权落地前，`thread_id` 应被视为访问凭据**：不要把它写进可公开的界面/日志展示，不要转发给无关第三方；
- 鉴权 + "thread 与用户绑定"是未来项（触发条件：出现第二个调用者/多用户部署）。

**其他登记**：thread 数量无上限（每个都是内存里的一份 checkpoint，无淘汰——与 `history` 无界增长同族，触发条件同为"存储/内存成为问题"）；重试语义未定义（网络超时后重发同一条 message 会在同一 thread 再跑一轮，history 多一条）——今天不解决，登记。

---

## Q4. `MemorySaver` 进程级共享：共享在组合根

**翻转点回顾**：evals 是"每条 case 新建 graph + saver"（隔离由构造保证）；HTTP 下必须**进程级单例**——否则每个请求新建 saver，记忆在请求间全丢，多轮直接失效。两者方向相反但不矛盾：**隔离单元不同**（eval 的隔离单元是 case，HTTP 的隔离单元是部署进程）。

**共享在哪**（三案对比）：

| 选项 | 形状 | 结论 |
|---|---|---|
| **A 组合根持有** | HTTP 依赖提供者里模块级 `MemorySaver()` 单例 + `lru_cache` 的图提供者（如 `app/api/deps.py` 或邻近新模块） | **采用**。与 `get_db` 同一注入机制（`dependency_overrides` 先例见 [tests/conftest.py:108-120](../tests/conftest.py)），测试可整体替成桩图 |
| B `app/agent/` 内建全局 | 像 `core/database.py` 的 engine 那样模块级 | 否。`app/agent/*` 的既定纪律是"不绑任何具体库/全局，由调用方注入"（graph.py 模块 docstring）——组合根负责装配，agent 层保持零全局状态 |
| C `app.state` + lifespan | 启动钩子创建 | 否。今天没有 lifespan 先例，且 Q5 的懒构图结论与之冲突；`app.state` 的测试替身也更绕 |

**"允许全局单例，但构造函数必须显式传入"（发起人倾向，按此展开）**：`build_agent_graph` 的 `checkpointer` 参数保持无默认值；单例由组合根创建、显式传入。这就是 §0 的对称性——**单例是设计对象（记忆的本体），不是默认值**。生产装配示意（Step 2 落地）：

```python
_saver = MemorySaver()  # 组合根：进程级唯一，跨请求共享

@lru_cache
def get_agent_graph():
    return build_agent_graph(
        llm=get_llm(),
        session_factory=async_session,
        checkpointer=_saver,   # 显式传入，签名不改
    )
```

**"进程重启 = 记忆全丢"（写死）**：这是已知且接受的语义（与 Day 9 选 `MemorySaver` 一致；持久化后端是未来的独立决定，M-9）。开发时 `uvicorn --reload` 每次重载都丢，属正常现象。**多 worker 部署更隐蔽**：每个 worker 进程有各自的 saver，同一 `thread_id` 的请求落到不同 worker 会表现为"记忆时有时无"——**部署 >1 worker 前必须先解决（Q7 触发条件 ②），今天 uvicorn 单进程不受影响**。

**测试策略**：`dependency_overrides[get_agent_graph] = lambda: build_agent_graph(stub_llm, test_sessionmaker, MemorySaver())`——生产单例与测试完全隔离；"提供者两次返回同一图/同一 saver"另配小测试钉住（Step 2）。

---

## Q5. 构图时机：首次请求（懒）

| 选项 | 行为 | 结论 |
|---|---|---|
| A 启动期构图 | `create_app`/lifespan 里建图，缺 Key 启动失败 | 否。`app/api` 的测试全部 `from app.main import app`——启动期调用 `get_llm()` 会把 `ZHIPUAI_API_KEY` 变成**跑任何 pytest 的前置**（包括 /health 的测试），把"测试永不依赖真 Key"的现状打破 |
| **B 首次请求（懒）** | `lru_cache` 提供者，首个 Agent 请求触发装配 | **采用**。`/health` 与 LLM 配置解耦；失败面 = 第一个 Agent 请求（503，见 Q6） |
| C 启动自检（只查配置不建客户端） | 启动时校验 Key 存在 | 否（今天）。价值真实（部署期即报"配错了"），但它同样需要绕过测试导入路径的机制，且今天无部署形态——记为未来项（Phase 9/10 有部署形态后重估） |

细节：`lru_cache` **不缓存异常**——配置缺失时每个请求都会重新尝试装配并 503；配置补上后自愈（真实场景里配置不常热改，但语义上"可重试"是对的）。构图本身是纯本地动作（无 IO），懒装配没有额外成本。

---

## Q6. 错误暴露：200 为默认，错误进响应体

**主判据按发起人倾向展开**："Agent 失败是业务失败，不是 HTTP 失败"—— 图能跑完 = HTTP 200；错误文本在 `errors` 字段里。完整五档：

| 场景 | HTTP | 响应体 |
|---|---|---|
| 请求体校验失败（缺 message / 超长 / thread_id 格式非法） | **422** | FastAPI 原生格式 |
| `thread_id` 合法但不存在（含进程重启后） | **404** | `{"detail": "Session not found: <id>"}`（现有 `NotFoundError` 处理器） |
| LLM 未配置（`LLMConfigError`，fail-closed） | **503** | `{"detail": "LLM 未配置：缺少 ZHIPUAI_API_KEY"}`（该异常消息本身经设计不含密钥/连接信息；Step 2 注册一个新处理器） |
| 图跑完（无论有没有错误） | **200** | 见下 |
| 图跑挂（未预期异常，含 `ToolInputMalformedError` 这类契约破坏） | **500** | 固定文案（现有约定，细节只进日志） |

**200 内部的三态**：

- `errors` 空且 `answer` 非空 → `answer_status="ok"`；
- `errors` 非空（无论 answer 有没有）→ `answer_status="failed"`，`errors` 照给——**"没取到数据"的原因是回答的一部分**；
- **`answer` 为空时（你问的那一格）→ 仍 200**，`answer: null`、`answer_status: "failed"`。**不升 5xx**，两个理由：① HTTP 层不应把 agent 内部的"产物可用性"判据再实现一遍（复制判据 = 两处漂移）；② "跑完但答不出"的信息量全在 `answer` 与 `errors` 两个字段里，映射成 500 固定文案反而丢失它。**留意一个观测口**：`answer` 空且 `errors` 也空 = 管线契约被静默破坏（analysis 按设计必写回答）——今天不特判，出现即按 bug 查（先观测、后机制）。这一格真管线不可达（analysis 三条路径必写非空回答），Step 2 用假图的用例单独钉住映射（tests/test_api_agent.py 的 `_FakeGraph`）。

**`errors` 是"本轮切片"，不是全量**：`errors` 在 State 里**跨轮累积**（turn_start 只归零五个单轮字段，四个累积 list 刻意不重置——[nodes.py:111](../app/agent/nodes.py)），"本轮"的切法由 `turn_boundaries` 决定（[state.py](../app/agent/state.py) 的 docstring 写死"消费者一律经 `this_turn` 切片"）。`turn_end` 一侧的读法即 `make_turn_end_node` 里的 `this_turn(state, "errors")`。**HTTP 是新消费者** → Step 2 已把切片助手提为 [state.py](../app/agent/state.py) 的公开 `this_turn` / `turn_start_index`（它就是 State 逻辑），nodes.py 不再自带副本（守卫：`test_slice_helpers_have_exactly_one_home_state_module`）。**切片同源由测试钉住——口径（发起人 2026-10-16）：不只测"HTTP 用了这个共享函数"，要测"两条路径读到的切片值一致"**。测试要**能失败**：构造"上一轮有错、本轮无错"的两轮状态——任一路径退化成读全量，值就不等；同时断言等于空切片，防"两边都读错且相等"（实测用例：tests/test_api_agent.py 的 `test_errors_are_current_turn_slice_matching_turn_end_judgment`，另断言全量 errors 仍非空——"干净"必须来自切片）。不允许复制一份"看着一样"的切法——这是"收口纪律"的又一应用。

**错误文本的出站安全**：`errors` 条目由节点/executor 生成，只含异常类型名与业务文案（Day 7 有测试钉住"errors 不携带 `str(exc)`"），可直接出站；500 仍然固定文案，原文只进服务端日志（现有约定不变）。

**命名裁定（B：改名区分，2026-10-16 发起人裁定）**：响应字段定名 `answer_status`（不用 `response_status`——避免与 HTTP 状态码混淆），`history` 条目的 `status` 更名为 `history_status`。两个判据各自合理（历史 status = "本轮有没有失败记录"的记忆语义；answer_status = "产物能不能直接用"的展示语义），但**相邻不同判据若同名，就是一处隐性约定**——改名让差异显式。落地四处：响应 schema 的字段名、State 的 `HISTORY_ENTRY_KEYS`、`turn_end` 写入点、intent 提示词里的键名说明（提示词若还说 `status`，模型读到的实际字段 `history_status` 就没人介绍过）。**不预测"零影响"的差异逐条核**：改动命中的消费者全部在编译期可见（键名改动会让所有引用点 ImportError 或 KeyError），全量测试 274 基线上先红 4 例（3 个读条目键的用例 + 1 个断言整条目相等的用例）后全绿，无一处需要行为适配。切片口径（上段）不变：`answer_status` 与 `history_status` 是**不同判据**，共享的只是"读本轮切片"这一实现。

---

## Q7. 并发约束：今天不做，写触发条件

**现状**：端点无任何锁。同一 `thread_id` 的两个并发请求会交错写同一份 checkpoint——`turn_boundaries` 按"入口时列表长度"计（[nodes.py:111](../app/agent/nodes.py)），交错即错配（Day 9 已登记的已知约束，[memory-design.md:143](memory-design.md)）。今天的调用方（演示/单人）天然串行，约束不成立。

**为什么现在不实现**：缓解的三种形态（进程内 per-thread `asyncio.Lock` / 忙碌时回 409 / 持久化后端 + 锁）各有牵连（锁表本身的内存管理、409 的客户端语义、后端选型），没有真实并发输入前选哪个都是猜。**先写死"不承诺同 thread 并发安全"，把触发条件挂上。**

**触发条件（满足任一即必须处理）**：

1. 出现多客户端 / 前端自动重试等并发调用场景；
2. **部署 >1 worker**——必须同时解决"共享后端"（否则记忆时有时无，见 Q4）与"串行化"两件事；
3. 观测到交错症状（如第二轮 history/边界异常，或 `BadRequest` 类状态错误）。

**另一条同日实测的并发约束（lru_cache 不防"并发首次调用"）**：`get_agent_graph` 是 `lru_cache` 的同步依赖，FastAPI 把同步依赖放线程池执行——两个并发首请求可能**都进入函数体**、各编译一份图，后到者覆盖缓存（离线探针实测：双线程同时首次调用，函数体被执行 2 次；缓存建立后的调用返回同一对象）。今天的实际代价只有"多编译一份本地图、丢掉一份"——**记忆不裂**，因为 saver 是模块级单例（§Q4），两份图共享同一 saver；**但这是隐性依赖**：若将来把 saver 挪进被缓存的函数体内，双构建会立刻变成"两份图两份记忆"，且不报任何错。缓解方向=**换显式单例**（模块加载期只构建一次，或用锁保证只构建一次）。触发条件与上面三条合并处理——>1 worker 部署或真实并发出现时，连同"共享后端 + 串行化"一起做，不单独为此引入锁。

**与 observability §7 的 T2 联动**：并发一出现，"日志与某个请求对上"的能力（`run_id`）从"想要"变成"必须"——T2 的触发表里**"接 HTTP 端点"这一格正是本次变更（已亮），但实施不在本步**（见 §9 越界提示）。

---

## Q8. 必红守卫翻新（不是删掉）

**现状**：[tests/test_agent_graph.py:552-561](../tests/test_agent_graph.py) 的 `test_no_http_endpoint_was_added_for_the_agent`——正则禁 `agent|chat|graph` 路径 + `EXPECTED_ROUTE_PATHS`（:44-50）精确路由表。

**它为什么存在**（写进翻新后的注释）：Day 5/6 留它，是防止"为了展示效果硬接聊天接口"——路由表精确断言 = 多一个路由就逼人回来看一眼，且当次决定是有意的（Day 8/9 的"HTTP 端点仍未做"多处盘点都引它）。

**为什么现在翻新**：端点由发起人在 Day 11 明确立项——"不加端点的决定"被"加端点的决定"取代，**这是决策变更，不是绕过守卫**。翻新形态（Step 2 执行）：

1. **保留"精确路由表"这个最强断言**，期待集加入 `POST /api/v1/agent/chat`；
2. 删掉 `agent|chat|graph` 正则（它会挡住所有合理命名；精确集合已覆盖它守的东西）；
3. 改名 + 注释：注释保留"当年为什么留、现在为什么翻新"两段历史——**git 能查到改动，查不到"这是有意的"**（沿用 `SYSTEM_PROMPT` 删除记录的处置方式）；
4. **同一提交内先红后绿**：加路由前先让旧守卫红一次（留档证明守卫在岗），再翻新到绿。

**翻新后它仍守什么**：任何**未申报**的路由出现即红（未来的端点要么进期待集、要么被拦）。

---

## 9. 越界提示（补充 2：登记，不在本步处理）

- **observability §7 T2**：触发条件"接 HTTP 端点"随本次变更**已亮**——并发后没有 `run_id` 就无法把日志和请求对上。实施（`run_id` + JSON line 落盘）不在本步、也不默认进 Step 2，等发起人裁定排序。
- **streaming-design.md 的 astream**：本设计只做"命名与载荷预留"（Q1），节点流/ token 流、R5（`content` 缺失）、`AsyncOpenAI` 决策全部不动。
- **Phase 8 / HITL**：`confirm_gate` 今天只能拦停并说明（不能恢复执行）；"暂停 → 等人工确认 → 继续"需要 `interrupt()` + `Command(resume)` 与**确认接口**（HTTP 线后续大项）——本次端点的 schema 不为它预设字段（Q1"刻意不返回"），届时连同确认流程一起设计。

---

## 10. 本文不回答的问题

- 鉴权 / 多用户隔离 / 限流（Q3 已标注风险，机制未设计）；
- 幂等键与重试语义（Q3 已登记）；
- 多 worker 部署形态与共享后端选型（Q4/Q7 触发条件）；
- 持久化 checkpointer（sqlite / PostgreSQL / Redis，M-9）；
- SSE / token 流的任何具体细节；
- `AgentChatRequest` / `AgentChatResponse` 的确切命名与 `message` 长度上限数值（Step 2 定稿并测试）。

---

## 11. Step 2 实施清单骨架（供裁定后对照）

| 文件 | 改动 |
|---|---|
| `app/schemas/agent.py`（新） | `AgentChatRequest` / `AgentChatResponse` |
| `app/api/routes/agent.py`（新） | `POST /api/v1/agent/chat`——薄路由：校验已由 Pydantic 完成 → 存在性判定（404）→ 选首轮 `new_agent_state` / 续轮 `{"user_input"}` → `ainvoke`（`thread_id` config）→ 组装响应（本轮切片）。不含业务判断（AGENTS.md §4 规则 6） |
| `app/api/routes/__init__.py` | include `agent.router` |
| `app/api/deps.py`（或邻近新模块） | `MemorySaver` 单例 + `lru_cache` 的 `get_agent_graph()`（§4 示意） |
| `app/api/error_handlers.py` | 新增 `LLMConfigError → 503` 处理器 |
| `app/agent/state.py`（改） | `this_turn` / `turn_start_index` 从 nodes.py 提为公开（切片单点实现，nodes.py 不再自带副本） |
| `tests/test_api_agent.py`（新） | 首轮/续轮、404（含"重启"模拟：新 saver）、422、503、200 三态、errors 切片一致性、单例同一性 |
| `tests/test_agent_graph.py` | 守卫翻新（Q8，先红后绿——当天加路由时旧守卫实测红过一次） |
| README.md | API 表 + 演示 curl + "尚未实现"盘点同步（包括跨轮评测节里的"HTTP 端点未做"） |

零真机（全桩）；不动 `evals/`。

§11 表中的一处落点与设计时预想不同（已按此落地）：切片助手没有留在 `app/agent/nodes.py` 提为公开，而是**挪到 [state.py](../app/agent/state.py)** —— 它就是 State 逻辑，且该模块的 import 白名单（仅 `operator` / `typing`）不需要为它加任何新依赖。

---

## 12. 裁定清单（2026-10-16 逐条裁定；Step 2 已按此落地）

1. **端点**：`POST /api/v1/agent/chat`，一次性 JSON；流式只预留命名与载荷（§Q1）。
2. **请求**：`{message, thread_id?}`；**响应恒回 `thread_id`**，客户端原样带回（§Q2）。
3. **thread_id**：只能服务端颁发；格式 `^[A-Za-z0-9_-]{1,64}$` 非法 → 422；未知 → 404；无鉴权阶段视为访问凭据（风险已标注）（§Q3）。
4. **共享**：组合根持单例 + `build_agent_graph` 显式传参、签名不动（§0 / §Q4）。
5. **构图时机**：懒（首次请求）；`LLMConfigError → 503`（§Q5 / §Q6）。
6. **错误**：200 默认（含 answer 空）；`answer_status` 判据 = "errors 空且 answer 非空"；与历史的 `history_status` **改名区分**（**裁定 B**，理由与落地见 §Q6 末）。
7. **并发**：不实现，三条触发条件已写死（§Q7）。
8. **守卫**：保留精确路由表断言 + 删除正则 + 注释留史（§Q8）。
