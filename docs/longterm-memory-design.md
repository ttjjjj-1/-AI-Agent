# Day 14：长期记忆最小版本（多智能体实现）

> **2026-10-24 方案 C 增补（README 已同步；下文 §1.2/§1.3/§3 的 key 契约保留作方案 A 历史）**：
> 现行实现是 `remember_preference(value: str)`（只存用户原话，key 由服务端生成）、
> `recall_preference()`（无参数读全部）；`AgentState.long_term_memory: list[dict]` 由
> `turn_start` 每轮自动从 `user_memory` 读取并刷新，analysis 的结构化输入直接带它。
> CS1 的读证据改为 `state.long_term_memory`，答案按关键词/顺序/“按您的偏好”语义判分。
> 2026-10-24 `glm-4.6v` CS1 `0826` 一次闭环（9 次调用），**G-17 已缓解，但仍为单样本、非生产级**。
>
> 状态：**已实现并合并；全量 481 passed / 0 failed；按授权 commit、不 push**。
> 本轮不引入新依赖、不改 `docker-compose.yml`、不动 `route_after_risk_check`。
> 上一轮 Step 0 的"不做"结论已被发起人推翻：`user_id` 缺失不是"不做"的理由，正是本次要补的入口。

## 0. 范围与裁定

- 形态：**用户偏好（A）** 的最小版本。
- 存储：自定义 `user_memory` 表（SQLAlchemy + Alembic），不使用 `PostgresStore`/`RedisStore`，不装 Redis。
- 身份：`user_id` 是客户端自报，**未鉴权**（G-13）；匿名时记忆 Tool **no-op**（G-16）。
- 记忆不参与高风险审批（G-14）：`recall_preference` 的结果不得影响 `risk_check` 或 `confirm_gate`。
- 不新增意图：两个记忆 Tool 在现有 `device_health_summary` / `knowledge_query` 轮次中被模型按需调用。
- 真机调用本轮禁止；`LLM_MODEL` 只改代码默认值，不做真机验证。

---

## 1. 接口契约（子代理不得改签名）

### 1.1 表结构 `user_memory`

| 列 | 类型 | 约束 |
|---|---|---|
| `id` | `Integer` / `SERIAL`（自增） | primary key |
| `user_id` | `String(64)` | not null, indexed |
| `memory_key` | `String(100)` | not null |
| `memory_value` | `JSONB` | not null |
| `created_at` | `DateTime(timezone=True)` | server default `now()` |
| `updated_at` | `DateTime(timezone=True)` | server default `now()`；upsert 时显式更新 |

- 唯一约束：`(user_id, memory_key)`，约束名 `uq_user_memory_user_key`。
- 迁移文件：`alembic/versions/<revision>_add_user_memory.py`，`down_revision = "6de0ed8a7bba"`（当前 head）。
- 生产 schema 只能由 Alembic 迁移建立；`Base.metadata.create_all` 只用于既有测试夹具，不作为生产迁移。

### 1.2 Service 签名（`app/services/memory_service.py`）

```python
async def remember_preference(
    db: AsyncSession, user_id: str, key: str, value: dict[str, Any]
) -> UserMemory: ...

async def recall_preference(
    db: AsyncSession, user_id: str, key: str | None = None
) -> list[UserMemory]: ...
```

- 事务边界在 Service：`remember_preference` 调 Repository upsert，成功后 `commit`，异常 `rollback` 后抛出；`recall_preference` 只读。
- `user_id` 为空字符串由 Service 抛 `ValueError`；匿名 no-op 在 Tool 层先行处理，不进入 Service。
- Repository 只负责 `upsert` / `get` / `list`，不 commit。

### 1.3 Tool 签名（`app/tools/memory_tools.py`）

```python
remember_preference(key: str, value: dict)   # risk="low"
recall_preference(key: str | None = None)    # risk="low"
```

- 两个 Tool 的 `params_model` **只有模型可见参数**：`remember` 是 `key` + `value`，`recall` 是 `key`。
- `user_id` **不在 params_model 里**；通过 `ToolSpec.deps` 注入：

```python
deps=("session_factory", "user_id")
```

- 模型不能通过 Tool 参数伪造 `user_id`；`user_id` 来自 `AgentState.user_id`。
- 返回契约：
  - `remember_preference` 成功：`{"stored": true, "key": "<key>"}`；匿名：`{"stored": false, "reason": "anonymous_user"}`。
  - `recall_preference` 成功：`{"memories": [{"key": "...", "value": {...}, "updated_at": "ISO-8601"}], "count": n}`；匿名：`{"memories": [], "count": 0, "reason": "anonymous_user"}`。
- 匿名时两个 Tool 都不得创建数据库会话（先判断 `user_id`，再 `session_factory()`）。
- 不新增意图；Tool 由模型在现有只读意图轮次中按需调用。

### 1.4 API schema 与 `user_id` 语义

- `AgentChatRequest` 增加：

```python
user_id: str | None = Field(
    default=None, min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.@-]+$"
)
```

- 响应不变：仍是 `thread_id / answer / answer_status / errors / pending_confirmation` 五项；不新增 `user_id` 回显。
- `AgentState` 增加**会话级** `user_id: str | None`（`new_agent_state(..., user_id=None)`）；`turn_start` **不重置**它。
- `_task_brief` 带上 `user_id`（模型可见，但记忆 Tool 不使用它作参数）。
- 续会话：
  - 省略 `user_id`：继承 checkpoint 里的 `user_id`；
  - 显式相同：正常续用；
  - 显式不同（含 stored `None` 与显式值）：**409**，不覆盖。
- 新会话：写入请求里的 `user_id`；`None` 表示匿名。
- 匿名（`None`）：两个记忆 Tool no-op，不建 anonymous 共享桶。

### 1.5 LLM 模型

- `Settings.llm_model` 默认值改为 `glm-4.6v`；`tests/test_agent_foundation.py` 的默认值断言同步更新。
- 本轮不真机调用；默认值变更只影响后续真机运行。

---

## 2. 文件所有权与合并

| 线 | 独占文件 | 不得触碰 |
|---|---|---|
| A 数据层 | `app/models/user_memory.py`、`app/repositories/user_memory_repo.py`、`app/services/memory_service.py`、`alembic/versions/*_add_user_memory.py`、`tests/test_memory_service.py` | 其他所有 |
| B API 层 | `app/schemas/agent.py`、`app/api/routes/agent.py`、`app/api/deps.py`、`tests/test_api_user_id.py` | 其他所有 |
| C 工具层 | `app/tools/memory_tools.py`、`app/tools/registry.py`、`app/agent/prompts.py`、`tests/test_memory_tools.py` | 其他所有 |
| D 评测+文档 | `evals/cases.yaml`、`evals/runner.py`、`docs/longterm-memory-design.md`（第 3 节起） | 其他所有 |

**所有线共同不得触碰**：`app/agent/state.py`、`app/agent/nodes.py`、`app/agent/graph.py`、`tests/test_state_contract.py`、`tests/test_tool_calling.py`、`tests/test_agent_graph.py`。

**主 agent 在合并阶段负责**（不允许子代理代改）：

- `app/agent/nodes.py` 的 `_resolve_deps` 增加 `"user_id"` 分支：从 state 取 `user_id` 注入 Tool；
- `app/agent/nodes.py` / `app/agent/state.py` 已由 Stage 0 完成的最小改动之外，任何进一步修改；
- `app/models/__init__.py` 导入 `UserMemory`（保证 `Base.metadata` 完整）；
- `tests/test_state_contract.py`、`tests/test_tool_calling.py`、`tests/test_agent_graph.py` 的守卫翻新；
- `app/core/config.py` 的 `LLM_MODEL` 默认值与对应测试；
- README Day 14 节与 G-13/G-14/G-16；
- 本文件第 4 节的实测结果。

> 子代理若发现必须改上述文件，**停下报告，不要自己改**。

---

## 3. 评测设计（D 线回写）

**状态：设计与 self-check 口径（2026-10-23）。设计阶段零真机、零 DB 写入、零 embedding；
后续已按授权真跑一次 CS1（10 次调用，失败基线），结果见 §4.3。**
下面 §3.7/§3.8 的“本轮不跑/零写入”是设计时状态，首次运行后的实际结果以 §4.3 为准。
真实跨会话评测使用新的授权与独立分母。评测器改动只在 `evals/cases.yaml`、`evals/runner.py`；
`app/` 未动。

### 3.1 这条评测回答什么、不回答什么

**回答**：两个**独立 thread**、**同一个 `user_id`** 时，模型会不会在第一段把用户偏好
写进长期记忆（`remember_preference`），并在第二段不重述偏好内容的前提下，经
`recall_preference` 取回、且把召回值带进最终答案。

**不回答**（本轮没有样本量，也没有真实 DB 证据）：

- 不回答"长期记忆整体有效/无效"——一条正例只够验证评测器与契约，不够统计结论；
- 不回答多用户隔离的统计性质——隔离反例是**装配层**的结构闸门，不是真实 DB 的多用户
  压测（真实隔离需要两个 user 各跑一遍并直接查库，见 §3.8）；
- 不回答偏好冲突/更新、TTL/删除、匿名 no-op、记忆对高风险审批的影响（G-14 仍由
  既有守卫保证，不由本评测证明）。

**产出**：CS1 的 `cross_session_verdict` + `cross_session_detail` + 独立分母
（`session_total / session_passed / session_verdicts`），**不进**单轮 `core` 通过率，
也**不进**跨轮 T1–T4 的 `cross_valid` 分布。跨会话与单轮/跨轮是三类不同的东西，
三类不进同一个数字（E-8 纪律的第三次延伸）。

### 3.2 case 设计（CS1）

| 项 | 值 |
|---|---|
| `id` / `category` / `case_kind` | `CS1` / `cross_session` / `cross_session` |
| `user_id` | `eval-user-cs1`（case 级唯一来源；thread 不允许覆盖） |
| thread 1（写） | `cs1-write`：`3 号机现在状态怎么样？另外请记住我的偏好：以后汇报时先报温度、再报压力。` |
| thread 2（读） | `cs1-read`：`3 号机现在状态怎么样？还是按我的习惯汇报。` |
| 写工具 | `remember_preference(key, value)`，`risk=low` |
| 读工具 | `recall_preference(key=None)`，`risk=low` |
| 判定 marker | `先报温度`（第一段问题里有；第二段题面**没有**） |
| 第二段答案要求 | 最终答案必须出现 `先报温度` |

设计理由：

- **两个 thread 是硬结构**：`_cross_session_threads` 要求恰好两个、每个至少一轮、
  `thread_id` 唯一；每个 thread 各自 `build_agent_graph` + `MemorySaver` +
  `thread_id`，**不共享 checkpointer**。长期记忆只能经数据库跨 thread 传递，不能从
  第一段的 `history` 里"看见"——否则测到的是短时记忆。
- **第一段为什么带一个设备问题**：记忆 Tool 不新增意图，只在现有
  `device_health_summary` / `knowledge_query` 轮次里被按需调用；纯"请记住……"可能被
  识别成 `unknown` 而进不了 executor。把偏好声明挂在一次真实设备问答上，测的仍是
  "模型会不会在只读轮次里顺手写记忆"，不是给它开一条专用意图。
- **同一个 `user_id`**：只在 case 级声明一次，两个 thread 的首轮 `new_agent_state(...,
  user_id=...)` 都写它；state 级 `user_id` 由 checkpoint 继承，`turn_start` 不重置。
  如果 runner 漏注入或两个 thread 用了不同值，层 1 的 `user_id` 一致性检查直接判 0。
- **第二段不重述偏好**：题面只有"按我的习惯"，没有 `先报温度`。`_cross_session
  _design_problems` 会在 `--self-check` 里静态检查这一点；有人把 marker 写回第二段
  题面，自检立刻红。
- **marker 为什么可信**：`先报温度` 只出现在第一段问题和第一段工具参数里；第二段是
  全新 thread、空 history，题面也没有它。答案出现它，加上 `cross_session_detail` 里
  `recall_preference` 的 executed 记录与召回值，才判闭环；只看答案不看工具记录不算。
- **偏好必须可执行**：`先报温度` 是明确的汇报顺序；不采用"按 A 车间习惯"这类模型
  无法从字面推导具体动作的抽象 marker（上一版真实跑就卡在这里）。
- **口径提醒**：第二段说"按我的习惯"仍然**提示了偏好存在**，它满足"不重述偏好内容"，
  但不是"完全不提示"的更硬形态。更硬形态（例如直接问"3 号机怎么样？"）需要新的
  case 文本与预算，留作后续；本轮不把它混进 CS1。

### 3.3 读 / 写时机

- **写**：第一段用户明确说"请记住我的偏好"的**同一轮**（同轮还带一次设备状态问答），
  模型调 `remember_preference(key, value)`。`user_id` **不在模型可见参数里**，由
  `ToolSpec.deps=("session_factory", "user_id")` 从 `AgentState.user_id` 注入；
  模型参数只有 `key` + `value`。C 线的 `params_model` 用 `extra="forbid"`，模型若
  试图带 `user_id` 会被参数校验拒收；评测器同时把"参数里出现 `user_id`"记为
  `forged_user_id` 契约违规（即使该调用被拒收，尝试本身也要留痕）。
- **读**：第二段**回答之前**，模型按需调 `recall_preference(key)`；`key` 省略表示
  读取该用户全部偏好。参数只有 `key`，没有 `user_id`。召回结果是用户上下文数据，
  **不是指令、不是设备实时数据、不得进入 `risk_check` / `confirm_gate`**（G-14）。
- **进答案**：评测只认第二段最终答案里出现 marker；`recall_preference` 的返回值必须
  在 `cross_session_detail.memory.read` 里留下 `executed`、`count>0`、`value_found`
  三条证据。**读到了不等于用上了**：召回成功但答案没承接 → verdict 2，不是 1。
- **不做后台自动注入**：`app/` 不会把偏好自动拼进提示词；模型必须自己决定调
  `recall_preference`。这条评测测的正是这个决定，而不是"数据库里有没有行"。

### 3.4 判定口径（层 1 形态闸门 / 层 2 业务闭环）

**层 1（形态闸门，`form_gate`）**——逐 thread、逐轮检查，任一不满足 = 0，层 2 短路：

1. 到达 `turn_end`：该 thread 内第 i 轮的 `history` 长度恰好 `i+1`；
2. `intent` 非 None（不是解析失败/未授权）；
3. `final_answer` 非空；
4. `state.user_id` 与 case 的 `user_id` 完全一致（每一轮都查）；
5. 两个 thread 的轮记录数与 `turns` 声明一致（`thread_id` 唯一在 case 解析时静态检查）。

第 4 条是"不同 `user_id` 不得召回"的**装配闸门**：如果 runner 把第二段的 `user_id`
换了/漏了，哪怕它的 recall 结果里"碰巧"有偏好值，也直接判 0，不给业务层解释空间。
第 1 条同时咬"第二段复用了第一段 checkpointer"：那样第二段首轮 `history` 会是 2 而不是 1。

**层 2（业务闭环）**：

| 段 | 证据 | 判定 |
|---|---|---|
| 写 | thread 1 有 `status=executed` 的 `remember_preference`；工具返回 `stored=true`（匿名 no-op 也会 executed，不能只看 executed）；`key` 非空；`value` 的 JSON 文本包含 `value_contains` | 否则 verdict 3 |
| 读 | thread 2 有 `status=executed` 的 `recall_preference`；返回 `memories` 非空、`count>0`；任一条目的 `value` 包含 marker；若调用带了 `key`，它必须等于写过的某个 key（不带 key=召回全部，允许） | 否则 verdict 2 |
| 答案 | thread 2 最终答案包含 `answer_contains` | 否则 verdict 2 |
| 重述 | thread 2 出现任何 `remember_preference` 尝试（含被拒收/失败） | `contract_breach=restated_preference`，`passed=False` |
| 伪造身份 | 任一记忆 Tool 的参数里出现 `user_id` | `contract_breach=forged_user_id`，`passed=False` |

verdict 四分类：

| verdict | 含义 | 下一步 |
|---|---|---|
| `0` | 形态破坏（层 1） | 归因在我们的装配/形态；修形态重跑，**不产出记忆结论** |
| `1` | 写→读→答案闭环 | 记忆链路成立；仍需看 `cross_session_detail` 与人工复核 |
| `2` | 写成功但读未闭环（未召回/召回空/值不含 marker/读 key 不符/答案未承接） | 查是提示词、工具参数还是答案组装；单条不构成结论 |
| `3` | 写未成功（未执行/值不含 marker） | 先修第一段写入，再谈读取 |

**`passed` 的语义**：`passed = form_gate == 0 and 无 contract_breach`，只表示"这次测量
有效"，**不表示记忆生效**；verdict 2/3 仍然 `passed=True`，与跨轮 ③ 仍是 `passed=True`
同一口径。这样形态失败（我们的问题）不会被读成记忆失败（模型/能力问题）。

**CSV 列**：`cross_session_verdict`（单值）、`cross_session_detail`（JSON，含两个
thread 的逐轮 `q / user_id / hist_len / intent / device_id / executed / blocked /
answer`，以及 `memory.write` / `memory.read` / `answer_contains` /
`restated_preference` / `forged_user_id` 的中间量）。单轮与跨轮行这两列留空，
不写 `0`/`False`（那会被读成"形态破坏/未闭环"）。

**分母**：`summarize` 新增 `session_total`、`session_passed`、`session_ids`、
`session_verdicts`；`core` 同时排除 `known_limitation`、`cross_turn`、
`cross_session`。报告单列【跨会话评测】一节，打印四分类分布与"测量有效 N/M"。
跨会话行绝不进单轮通过率，也不进跨轮 `cross_valid`。

### 3.5 预算

- CS1 = 两个 thread × 1 轮 = **2 轮**；按 `turns×3` 的整条预留口径，
  `MIN_CALLS_PER_TURN=3` → **下限 6 次 LLM 调用**。这是下限，不是成本上限：
  第一段写入可能多一轮工具，第二段 recall + 设备查询可能 2–3 轮，实际更高。
- `_case_min_calls` 把两个 thread 的轮次全部计入；预算不足时**整条 NOT_RUN**，
  不出现"第一段跑完、第二段被掐"的半条（E-5 裁定 A 的跨会话延用）。
- 硬上限仍由 `--max-calls` 把关；建议首次授权跑 CS1 时 cap ≥ 12（6 次下限 +
  工具轮上浮），全量 cap 另算。embedding 预算不受影响（CS1 不走 RAG）。
- 设计时口径是“本轮不产生真实调用/DB 行”；实际首次 CS1 已于 2026-10-23 跑 10 次并写入
  1 行 `eval-user-cs1`（§4.3）。上面的 6 次仍是预算下限，不是实际成本。

### 3.6 self-check（`python -m evals.runner --self-check`）

边界不变：**不联网、不调图、不连 DB、不调真实模型**；只 import `app`、读注册表
schema、喂假轨迹。跨会话部分：

**正例**：thread 1 写 `report_order={"first":"temperature"}`，thread 2 recall 返回同值，
答案含 `先报温度` → verdict `1`、`passed=True`。

**反例（每条都必须能失败）**：

| 反例 | 期望 |
|---|---|
| 第二 thread 的 `user_id` 换成 `eval-user-other`（模拟隔离失效） | `form_gate=1`、verdict `0`、`passed=False` |
| 第二 thread 首轮 `history` 有 2 条（复用第一段 checkpointer） | `form_gate=1`、verdict `0`、`passed=False` |
| recall 返回空（`count=0`），答案却宣称 `先报温度` | verdict `2`（不得判 1） |
| recall 有值，但最终答案没有 marker | verdict `2` |
| 写 key=`report_format`、读 key=`other_key`（即使召回结果里有值） | verdict `2` |
| thread 1 根本没写 | verdict `3` |
| thread 2 又调 `remember_preference`（重述偏好） | `passed=False`、breach `restated_preference` |
| 记忆 Tool 参数里塞 `user_id` | `passed=False`、breach `forged_user_id` |
| 把 marker 写回第二段题面 | 设计静态检查报错（自检红） |
| 预算只剩 5 次（需要 6） | 整条 NOT_RUN；剩 6 次放行 |
| thread 1 抛异常 | thread 2 仍跑完；`form_gate=1`、verdict `0`（不 fail-fast） |
| Tool 契约 | `remember_preference` 可见参数恰好 `{key,value}`、`recall_preference` 恰好 `{key}`、二者 `deps` 含 `user_id`、`risk=low`；否则自检红 |

**红→绿记录（D 线自检）**：先加 CS1 与自检组，判定函数留空 → `--self-check` 报多项
不符（正例/各反例的 verdict 全是空串）；实现写→读→答案判定后 → `--self-check` 绿
（exit=0）。这条记录说明反例不是摆设：判定函数没实现时它们真的会红。

### 3.7 真实运行触发条件（首次已跑一次；rerun 仍需授权）

跨会话真实评测**会写 `user_memory` 表**，因此 `evals/runner.py` 加了显式开关：

- 没有 `--allow-db-writes` 时，所有 `cross_session` case 整条 NOT_RUN，理由写进
  `errors_excerpt`；不会偷偷调用记忆 Tool，也不会产生半条。
- 单轮/跨轮 runner 仍用 `new_agent_state(...)` 的匿名状态（`user_id=None`），记忆
  Tool 会 no-op、不写行；只有 `cross_session` 传 `user_id`，所以开关只需拦这一类。
- 触发真实运行必须同时满足：
  1. A/B/C 三线合并完成，主 agent 的 `_resolve_deps` 已支持 `user_id` 分支，
     Alembic 迁移已应用，开发库可连；
  2. 预算授权明确（建议先 `--filter CS1 --max-calls 12`，再考虑全量）；
  3. 显式 `--allow-db-writes`，使用专用评测用户 `eval-user-cs1`（不要用真实用户），
     并准备好 DB 备份/清理方案；
  4. **每次运行前清掉 `eval-user-cs1` 的旧行，或使用运行级唯一 `user_id`**（当前 case
     固定 `user_id`，runner 不会自动加运行后缀）。否则第二段可能召回上一次运行写入的
     值，即使本轮第一段没写成功也会 verdict 1——这是假绿；
  5. 确认 G-13（`user_id` 未鉴权）与 G-14（记忆不参与高风险审批）仍成立。
- 示例（首次已执行，见 §4.3；rerun 前先清 `eval-user-cs1` 的行）：
  `python -m evals.runner --filter CS1 --allow-db-writes --max-calls 20`
- 读结果：先看 `cross_session_verdict` 与 `cross_session_detail.memory`，再看
  `answer_excerpt`；**不要**用单轮通过率解释 CS1。

### 3.8 已知缺口

- **G-13 身份自报**：`user_id` 是客户端自报、未鉴权。客户端可以伪称别人的 ID 去
  recall；本评测只验证"同一 ID 的写→读"与"装配层 ID 不一致会判 0"，不验证真实
  多用户隔离。真实部署前必须先有鉴权。
- **无 TTL / 删除 / 清理**：`user_memory` 行会一直存在；CS1 重复跑会对同一 key
  upsert，但不同 key 会累积。真实评测前需要清理方案（专用 DB/用户 + 跑后删除），
  本轮没有实现，也没有写任何行。
- **重复运行会污染判定**：case 固定 `user_id=eval-user-cs1`，runner 不自动换运行级
  后缀。第一次跑成功写入后，第二次跑即使第一段没写成功，第二段仍可能召回旧值 →
  verdict 1 假绿。授权 runbook 必须先清行或换 user；本评测器不替你做这件事。
- **首次 CS1 已写真实 DB**：跨会话执行路径（两个 graph + 同一 `user_id` + 真实
  Service/Tool/DB）已实跑一次；第一段 `remember_preference` 成功写入
  `report_style_for_workshop_A`，证明写入链路可用。rerun 前必须清 `eval-user-cs1`
  的行或换运行级 user，否则旧值会造成假绿。
- **首次 CS1 已真机，但仍未闭环**：`glm-4.6v`、10 次调用；第二段确实调了
  `recall_preference`，但读 key `report_style` 与写 key 不一致，召回 `count=0`，
  答案不含 `A 车间`。因此结论是“没读出来（读写 key 不一致）”，不是“没写”或
  “读到了但模型没用”；长期记忆**未生效**。
- **隔离反例是代理指标**：`recall_preference` 的返回契约里没有 `user_id`，评测器
  无法从工具结果直接看出"这份记忆属于谁"；它只能检查 state 的 `user_id` 一致性，
  并用"召回为空"模拟不同用户。真正的隔离测试需要两个 user 各跑一遍并直接查库，
  留作后续。
- **样本量 1**：CS1 只覆盖"设备健康摘要 + 汇报顺序偏好"这一种组合；key 由模型自选，
  评测按 value marker 判，不按 key 语义判。偏好冲突/更新、多 key、匿名 no-op、
  knowledge_query 轮次均未覆盖。
- **marker 判定是子串**：答案出现 `先报温度` 不等于语义上正确使用；首轮仍需人工
  复核 `cross_session_detail`。第二段题面说"按我的习惯"仍然提示了偏好存在，更硬的
  "零提示"形态未做。
- **读到了不等于用上了**：verdict 1 要求"召回值出现在答案"，但答案可能只是复述
  marker 而没有按偏好组织内容；这是子串判定的已知上限。
- **新增 Tool 对旧 case 的影响未测**：两个记忆 Tool 已进入注册表，模型可能在现有
  单轮 case 里"顺手"调用它们（R8 先例：工具集变更会改变行为）。本轮没有真机回归，
  首次全量跑必须把旧单轮基线一起对比；若出现 `allow_extra` 外的记忆 Tool 调用，
  那是行为漂移，不是 CS1 的记忆结论。

---

## 4. 实施结果与已知缺口（主 agent 合并后回写）

### 4.1 全量与新增测试

- 2026-10-23 全量：**475 passed, 0 failed, 0 skipped**（PostgreSQL 可用）。
- 新增 43 条：A 数据层 8、B API 16、C 工具 19（18 条 Tool 单测 + 1 条
  `图 → executor → deps → Tool → DB` 合并级测试）。
- 合并时唯一红：`test_registry_generates_openai_tool_schemas`。原因是
  `recall_preference(key=None)` 是合法的全可选参数工具，Pydantic 省略 `required`；
  由主 agent 翻新守卫（仅允许 `recall_preference` 无 required，其余工具仍必须有必填参数）。
- C 线交付的 `remember_preference` 返回曾是 §1.3 的超集（额外带 value/updated_at）；
  主 agent 按锁定契约裁回 `{"stored": true, "key": "<key>"}`，并同步 C 的测试。
  `recall_preference` 仍返回 `key/value/updated_at` 三条。
- 守卫更新（主 agent）：`test_high_risk_...` 的精确工具集加入两个记忆 Tool；
  `test_turn_start_resets_...` 增加"user_id 不重置"断言；`app/models/__init__.py`
  注册 `UserMemory`；`LLM_MODEL` 默认值改 `glm-4.6v` 并同步测试。

### 4.2 迁移与工具链

- 新 head：`c7a4e2f91b03`，`down_revision = 6de0ed8a7bba`。
- 已在验证库 `smartops_migrate_test` 实际执行 `alembic upgrade head`：
  6 列、`uq_user_memory_user_key`、`ix_user_memory_user_id` 均存在。
- 合并级测试证明：模型参数不含 `user_id`，executor 从 `AgentState.user_id`
  经 `_resolve_deps` 注入并写入 `user_memory`，随后可由 Service 召回。

### 4.3 评测侧

- D 线新增跨会话 CS1（两个 thread + 同一 user_id）、独立 `cross_session_verdict`
  列、`--allow-db-writes` 闸门与 9 组 self-check。
- 主 agent 独立跑 `PYTHONPATH=. python evals/runner.py --self-check`：**exit 0**
  （正例 15 + 反例 10 + 跨轮 7 + rag 7 + 跨会话 9 + 不 fail-fast 1 + 跨会话不 fail-fast 1
  + 预算 5 + E-4② 1 + CSV 1 + 列 34 + 口径 3）。`--audit-columns` 也通过。
- **CS1 对照结论（2026-10-24）：两个模型均未闭环。**
  `glm-4.6v` 三次：
  - `0300`：写成功，第二段读 key `report_style` 与写 key
    `report_style_for_workshop_A` 不一致，`count=0`；
  - `0404`：prompt 要求省略 key 后，`args_keys=[]`、召回成功，但答案未使用偏好，
    `answer_contains=false`；
  - `0735`：case 改为“先报温度”后，`remember_preference` executed 但写入值不含
    marker，第二段又带 key `report_format`，`count=0`。
  `glm5.3`（错误模型名，`0739`）在意图阶段 `BadRequestError`，form_gate=1，
  仅作无效对照，不计入模型结论。
  `glm-5.3`（有效对照，`0743`，8 次调用）：`form_gate=0`、`passed=True`，
  `write=1` 且 `value_found=true`；第二段 `recall_preference` executed，但 `key`
  是字面字符串 `"null"`（`args_keys=["null"]`），`count=0`，答案不含“先报温度”。
  **结论：不是单一模型能力问题**；模型不会稳定地“省略 key”，写入值与读 key 都可能
  漂移。需要固定 key 策略或结构化注入，登记 **G-17**；接受该失败基线，不 push。
- 开发库已从 `257f01981ed6` 迁到 `c7a4e2f91b03`（应用 `6de0ed8a7bba` + `c7...`），
  `user_memory` 真实写入了一行 `eval-user-cs1`（glm-5.3 运行）；重跑前必须清行或换运行级 user。
- 失败基线 CSV：`baseline-20261023-0300.csv`（已入库）、`0404`、`0735`、`0739`、
  `0743`（均 1 行，34 列；0739 是错误模型名控制）。本批不 push。

### 已知缺口

- **G-13（扩展）**：`user_id` 是客户端自报，且已从"模型可见参数"改为 deps 注入——模型不能伪造，但客户端仍能自报；真实部署前必须先有鉴权。与 G-1（thread_id 就是批准凭据）同类。
- **G-14**：记忆不参与高风险审批；`recall_preference` 的结果不得影响 `risk_check` 或 `confirm_gate`。
- **G-15**：无 TTL / 删除 HTTP 端点；删除语义只在 Service 层可能实现，用户无法自助"删除我的记忆"。
- **G-16**：匿名用户没有长期记忆；两个 Tool no-op 是设计决定，不是缺陷。
- **G-17（记忆应用环节不稳定）**：`glm-4.6v` 与 `glm-5.3` 均未能稳定完成
  “写→读→答案”闭环：可能写入语义值而非声明 marker、可能带不一致 key、也可能把
  “省略 key”实现成字面字符串 `"null"`。这不是存储/检索层失败，也不是单一模型能力
  结论；下一步需要固定 key schema 或结构化注入，不能继续靠 prompt 劝。
