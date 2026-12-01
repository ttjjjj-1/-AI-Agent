# Day 13：Phase 8 HITL 设计与 Step 2 实现

> **Day 17 G-3 更新（2026-10-25）**：生产 `AsyncPostgresSaver` 下 `confirm`/`cancel` 已用 PostgreSQL
> 事务级 advisory lock（`pg_try_advisory_xact_lock(hashtextextended(thread_id, 0))`，经 SQLAlchemy
> async session 在同一事务内持有）串行化同一 thread；抢锁失败立即返回 **409**
> `{"code": "confirmation_in_progress", "message": "..."}`。G-3 因此**部分闭合**；
> **`/chat` 仍不持锁**，chat 与 confirm 的竞态登记为 **G3-5**，本轮按裁定不修。
> 全量 **524 passed**（3 条并发锁测试 + 4 条存储层 G-9 矩阵，其余为既有回归）。
>
> **Day 16 M-9 更新**：生产 checkpointer 已切到 `AsyncPostgresSaver`；HITL pending
> 由 PostgreSQL 持久化（桩测覆盖跨 saver 实例的 `approval_id/call_id` 不丢；真实两进程普通轮已验证，HITL 真机 resume 待预算）。
> “并发 confirm 可能都通过 pending 检查”的旧结论保留为 Day 16 时点；Day 17 已由会话锁处理 confirm/cancel 路径。
> 测试默认仍 `MemorySaver`。详见 [docs/postgres-checkpointer-design.md](postgres-checkpointer-design.md)。

> **Day 15 更新（2026-10-24）**：D-3 已实现——HITL 图新增 `propose_control`
> 与 `route_after_risk_check_hitl`，`device_control` 走“提案→pending→确认→模拟执行”；
> `threshold_change` 仍只拦停。下文“D-3 本批不改 / 意图级不可执行”保留为 Day 13 时点。
> Day 15 全量 **513 passed**，真机冒烟 10 次；详见 README「D-3 + 可观测性（Day 15）」。
>
> 状态：Step 1 设计已验收；Step 2 已按裁定 **N-7 B / D-1 H1 / D-2 / D-3 / D-4** 实现，
> 全量 **432 passed / 0 failed**；HTTP 冒烟已通过（2 请求、桩 LLM、0 真机）；
> 已 push 到 origin/main。
> 实现范围：`app/tools/control_tools.py`、`app/agent/{state,nodes,graph,prompts}.py`、
> `app/schemas/agent.py`、`app/api/routes/agent.py`、`tests/test_hitl.py` 及既有守卫翻新。
> **未动 `evals/`，未改 `route_after_risk_check`**（D-3 本批不改）。
> 证据版本：LangGraph **1.2.15**（conda `agentops`）。探针只用一次性内存图，不调真实 API、不读写开发库。
> 前置：Day 13 Step 0 的只读枚举。Step 0 的一条结论在本文件 §1 被探针修正（见 §1.3 第 5 条）。

---

## 0. 九个答案速览

| # | 问题 | 本设计的结论 | 对应节 |
|---|---|---|---|
| 1 | N-9：`aupdate_state` 会不会让 pending interrupt 消失？ | **会消失，但只是"观测层"消失**；`Command(resume=...)` 仍能恢复；`as_node="confirm_gate"` 会直接伪造完成、跳过闸门。因此禁止 update，pending 只认 `snapshot.interrupts`。 | §1 |
| 2 | 模拟控制工具契约 | `simulated_device_control`：`risk="high"`、只读设备档案后返回 `simulated: True`、明确说明未操作真实设备；配"未确认不执行 / 确认后执行"两条核心测试。 | §2 |
| 3 | Payload | 自定义、可 JSON 序列化、**确定性**的 pending 载荷 + `approval_id` 绑定；resume 只带决定，不带参数。 | §3 |
| 4 | Resume 语义 | `Command(resume=<dict>)`；单 pending 时 dict 原样送达；**整个节点从头重跑**；所以 gate 必须零副作用。 | §4 |
| 5 | Resume 后路径 | `confirm_gate → execute_approved → analysis`。只执行被批准的那一条，不再问模型，也不回 executor。 | §5 |
| 6 | 状态机新集合 | 非 HITL 图保持 **14 条**（无 `execute_approved` 节点）；HITL 图 **16 条**（+ confirm_gate→execute_approved、execute_approved→analysis）。旧边集守卫在非 HITL 仍绿；HITL 新增边集测试。`tool_inputs` 的"唯一写入方"守卫会红，需显式放宽为两个只追加写入方。 | §6 |
| 7 | HTTP 三案 | 裁定 **H1**（chat 内联 pending + confirm/cancel）；H2（多一个 GET pending）/ H3（chat 兼任 confirm）不采用。 | §7 |
| 8 | `answer_status` 新值 | 增加 `"pending_confirmation"`；撞精确键守卫（预期红一次）；pending 时 `answer=null`，**不得回上一轮的旧答案**。 | §8 |
| 9 | N-7 三案 | 裁定 **B**：显式取消端点 `/agent/cancel`；A（只拒绝）/ C（单端点枚举）不采用。 | §9 |

> **本设计只打通"工具级风险闸门"，不是意图级高风险的主场景。**
> 用户直接说"停机 3 号"会被识别成 `device_control`；现有 `route_after_risk_check` 对高风险意图**直接去 confirm_gate，executor 根本不会运行**，所以没有"具体的工具调用"可供批准，仍然只得到拦停说明。真正能走"暂停 → 确认 → 执行"的路径是：低风险意图下模型调用了 `simulated_device_control` → executor 的工具级风险门拦住 → 闸门暂停。见 §2.5 与 D-3；本设计不偷偷改这条路由。

---

## 1. N-9 证伪：`aupdate_state` 会不会让 pending interrupt 消失？

### 1.1 探针方法

一次性脚本从 stdin 喂给 Python，不落仓库文件。图：

```text
START → gate（调用 interrupt({"type": "hitl", ...})）→ after → END
```

编译时挂 `MemorySaver`，`thread_id` 固定；每一步用 `aget_state` 读 `next / interrupts / tasks / values`。不接 LLM、不接数据库。

### 1.2 观测结果（原样摘要）

```text
A. 默认 aupdate_state（不给 as_node）
   STATE1  next=('gate',)  interrupts=[('cb3b...', {'type':'hitl','q':'approve?'})]
   UPDATE  ok
   STATE2  next=('gate',)  interrupts=[]  values={'stage': 'patched-by-update', ...}
   RESUME  Command(resume={'approved': True})
           -> {'log': ["resumed:{'approved': True}", 'after'], 'stage': 'after'}
           -> gate 节点执行了第 2 次（enters=2）

B. 全新线程，单个 pending，直接 resume 一个 dict
   -> interrupt() 返回值 = {'type':'hitl','approved':True,'operator':'u1'}
   -> 整个 dict 原样送达，没有按 interrupt_id 拆包
   -> 节点执行了第 2 次

C. aupdate_state(..., as_node='gate')（把更新伪装成 gate 节点的完成）
   STATE   next=('after',)  interrupts=[]  values={'stage':'patched-as-gate', ...}
   RESUME  Command(resume={'approved': False})
           -> {'log': ['after'], 'stage': 'after'}
           -> gate 被完全跳过，resume 值被丢弃

D. pending 线程上直接发一个新的普通输入（不叫 resume）
   -> 新的一次 run 从 START 开始；新输入合并进 values
   -> 旧的 pending 被一个新的 interrupt 替换（新 id），next 仍指回 gate

E. 完成之后再发一次 Command(resume=...)
   -> 返回最终 state，没有报错（不能把"没报错"当幂等保证）

F. 不挂 checkpointer，编译并运行同一个 interrupt 图
   -> 输出包含 __interrupt__，after 没有执行
   -> 没有 checkpoint 可供恢复

G. 默认 aupdate_state 之后看 tasks
   -> tasks[0].interrupts 从 True 变 False
   -> snapshot.interrupts 为空，next 仍然是 ('gate',)
```

### 1.3 结论

1. **A + G：pending 在"观测层"消失，但续跑能力还在。**
   `aupdate_state` 会清掉 `snapshot.interrupts` 和 `tasks[].interrupts`，却不改变 `next=("gate",)`；随后 `Command(resume=...)` 仍会重跑 gate 并把值送进去。
   危险点不是"恢复不了"，而是**端点如果只看 `next` 就以为还有 pending，或者只看 `interrupts` 就以为已经取消——两种判断会给出相反的答案**。设计上把 `snapshot.interrupts` 定为唯一 pending 标记，并且**禁止在 `app/` 里调用 `aupdate_state` / `update_state`**。

2. **C：`as_node="confirm_gate"` 是最坏的形态。**
   它把这次 update 伪装成"gate 节点已完成"，`next` 直接跳过 gate，resume 值被丢弃。如果确认端点错误地用了它（哪怕只是为了写一个 `approval` 标记），人工确认就被完全绕过，而且不报错。**任何情况下都不用 `as_node` 更新被中断的线程。**

3. **B：单个 pending 时，resume 的 dict 原样送达。**
   不需要 `{interrupt_id: value}` 的映射；只有多个 pending 才需要按 id 打包。本设计用 §6 的结构守卫保证"每轮最多一个 interrupt"，所以端点可以只传一个决定对象。

4. **D：pending 线程上发普通新消息，会替换 pending。**
   它不会执行高风险操作（所以不是"越权执行"），但它会**静默丢掉待确认请求**，并且让一个没有走完的回合被新输入覆盖。所以 chat 端点必须在调用图之前检查 pending，有 pending 就 409，不允许"发句话把闸门顶掉"。

5. **F：修正 Step 0 的一条说法（重要）。**
   Step 0 把源码里的 `suppress interrupt` 读成了"无 checkpointer 时静默吞掉、节点继续往下走"。探针证伪了"继续"这一半：节点**停住了**，`after` 没有执行，返回值里带着 `__interrupt__`；坏处不是"悄悄继续"，而是"停住但永远无法恢复"。
   N-2 的结论不变：**编译带 `interrupt()` 的图却没有 checkpointer，必须显式报错**；只是理由从"会被吞"改成"会产生一个不可恢复的暂停"。

6. **E：不要依赖框架的重复 resume 行为。**
   第二次 resume 没报错，但这只是当前版本的实现细节。确认端点用"没有 pending → 409"作为契约，不把框架行为当幂等保证。

### 1.4 由此固定的四条设计约束

| 约束 | 落点 | 守卫 |
|---|---|---|
| pending 只认 `snapshot.interrupts`，不认 `next` | HTTP 路由 / 闸门 | 端点测试；N-9 语义回归测试 |
| `app/` 禁止 `aupdate_state` / `update_state`（含 `as_node`） | 全 `app/` | AST 扫描 + 有牙测试 |
| 有待确认时，chat 不得开始新一轮 | chat 端点 | 409 测试 |
| 取消/拒绝必须是 resume，不是 update | 闸门 / 端点 | 网关测试 + AST 守卫 |

> 这是"空集合假绿"教训的第四次应用：**"禁止 update"这条 AST 守卫必须配一个喂假源码的有牙测试**，否则扫描器写坏了会永远返回空集合，看起来全绿。同时断言扫描到的文件数大于 0（不能扫了个空目录）。

---

## 2. 模拟控制工具契约（N-1）

### 2.1 命名：为什么不是中文"模拟"

工具名会进 OpenAI-compatible 的 `tools` schema。function name 的合法字符集是 ASCII 字母、数字、下划线、短横线——**中文名会让模型无法通过 schema 调用**，等于没有这个工具。

所以：

- 调用名：`simulated_device_control`（`simulated` = 模拟；前缀就是给模型看的标签）。
- 中文"模拟"必须出现在**工具描述、返回值和说明文本**里，人能看到：
  - description 以`【模拟操作】`开头；
  - 返回值含 `simulated: True`；
  - 返回值的 `note` 明确写"未向任何真实设备下发指令"。

这不是绕过"命名带模拟"的要求，而是唯一能让工具真正被调用的写法。字面中文名会得到一个"模型永远调不到"的工具。

### 2.2 契约

```python
# app/tools/control_tools.py（提案）
class SimulatedControlParams(BaseModel):
    device_id: int = Field(ge=1)
    action: Literal["start", "stop"]

async def simulated_device_control_tool(
    device_id: int,
    action: Literal["start", "stop"],
    session_factory,
) -> dict:
    # 只读设备档案：证明目标是真设备；不写库、不下发指令、不出网
    async with session_factory() as session:
        device = await device_service.get_device_or_raise(session, device_id)
    return {
        "simulated": True,
        "dispatched_to_device": False,
        "device_id": device.id,
        "device_code": device.device_code,
        "device_name": device.name,
        "action": action,
        "note": "这是模拟操作：未向任何真实设备下发指令，结果仅用于验证人工确认链路。",
    }
```

| 项 | 值 | 理由 |
|---|---|---|
| 调用名 | `simulated_device_control` | 模型可调用的 ASCII 标识；`simulated_` 是机器可见的"模拟"标签 |
| 中文标签 | description 开头 `【模拟操作】`；返回值 `note` | 人可见的明确说明 |
| 参数 | `device_id: int >= 1`、`action: Literal["start", "stop"]` | 只覆盖启停；改阈值等不在本工具 |
| 风险 | `risk="high"` | 让 executor 的工具级风险门第一次有真实注册条目 |
| 依赖 | 默认 `deps=("session_factory",)` | 只读设备档案需要 Service；不直接碰 SQL |
| 副作用 | 无写库、无网络、无真实指令 | 明确是 mock；不是"假装生产功能" |
| 失败路径 | 设备不存在 → `DeviceNotFoundError`，批准后的执行以 FAILED 结束 | 真实失败，不掩盖 |

### 2.3 四条约束的落点与测试

| N-1 约束 | 实现 | 核心测试 |
|---|---|---|
| 命名带"模拟" | `simulated_` 前缀 + description/note 中文说明 | 工具 schema 测试：name 与 description 含可识别的模拟标签 |
| 返回值含 `simulated: True` + 明确说明 | 见上 | 直接调用工具：`simulated is True`、note 含"未向任何真实设备下发指令" |
| `risk="high"` | 注册表条目 | 工具集守卫：高风险集合恰好是它；executor 分支不执行 |
| 未经确认不得执行 / 确认后执行 | 下面的图测试 | 未批准：`ForbiddenSessionFactory` 证明连库都没碰、工具函数没被调用；批准：真的读了设备档案并返回 `simulated: True` |

### 2.4 它走哪条路

```text
低风险意图（例如 device_health_summary）
  → executor 调模型
  → 模型调用 simulated_device_control
  → executor 的 spec.risk == "high" 分支：写 blocked 条目、risk_level = "high"、不执行
  → route_after_executor → confirm_gate
  → HITL gate：interrupt(pending)（暂停）
  → 人工 approve
  → execute_approved：只执行这条 blocked 条目
  → analysis → turn_end
```

未注册工具（`resolve()` 返回 `None`）**永远不可批准**：闸门不会为它发 interrupt，仍然只留拦截说明。这条不能因为 HITL 而放宽。

### 2.5 重要边界：意图级高风险今天没有具体调用可批准

现状（Step 1 设计时的 `route_after_risk_check`；行号以代码为准）：

```python
def route_after_risk_check(state):
    return "confirm_gate" if state.get("risk_level") == "high" else "executor"
```

而 `risk_check` 对 `device_control` / `threshold_change` 直接判 high。所以：

- 用户说"把 3 号机停机" → intent = `device_control` → `risk_check` high → **confirm_gate**；
- executor 不运行，模型没有机会提出 `simulated_device_control(device_id=3, action="stop")`；
- 闸门没有具体的 `tool / call_id / args` 可以放进 pending 载荷；
- 即使加了 interrupt，人也不知道在批准哪一条调用；批准后也没有东西可执行。

本设计**不偷偷改这条路由**。它只完成 N-1 要求的工具级路径：模型在低风险意图里提出高风险调用时，工具有真实的确认→执行闭环。要让"停机 3 号"这个主场景也走确认→执行，需要另一个裁定（D-3：把 executor 的"提议"放到闸门之前，或引入专门的提案节点）。在 D-3 未裁定前，本设计不宣称"HITL 已覆盖设备控制"。

---

## 3. Payload（N-10：自定义，不引入 langchain）

### 3.1 interrupt 载荷

```json
{
  "type": "high_risk_approval",
  "approval_id": "9f2c...（32 hex）",
  "tool": "simulated_device_control",
  "call_id": "call_abc123",
  "args": {"device_id": 3, "action": "stop"},
  "args_raw": "{\"device_id\": 3, \"action\": \"stop\"}",
  "risk": "high",
  "summary": "高风险操作 simulated_device_control，参数 {\"device_id\": 3, \"action\": \"stop\"}",
  "message": "高风险操作需要人工确认；批准后只会执行下列这一条调用，不会执行同一轮里的其它调用。"
}
```

要求：

1. **只从持久化的 blocked 条目构造**，不从模型的新输出构造。blocked 条目在 executor 返回时已经写进 checkpoint，闸门重跑时还能读到它。
2. **确定性**：同一 `tool + call_id + args_raw` 每次重跑得到同一个 `approval_id`，不生成随机数、不带当前时间。整节点重跑是既成事实（§4.2），载荷一变，人工看到的和恢复时校验的就对不上。
3. **JSON 安全**：只放字符串、数字、布尔、dict、list。`MemorySaver` 的序列化不接受任意对象；时间戳之类的东西不进载荷（审计缺口见 §10）。
4. **一条批准只对应一条调用**：同一轮若有多条 blocked 高风险调用，只提交第一条可批准的；其余不执行，并在 `summary`/`message` 里列出。不做"一次批准一批"。

`approval_id` 的计算（唯一实现，闸门与端点共用同一函数）：

```text
sha256(tool + "\x1f" + call_id + "\x1f" + args_raw).hexdigest()[:32]
```

它是**绑定标识，不是密钥**。它防止"批准 A 却被应用到 B"，防不了伪造；真正的凭据是 thread_id（§10 N-6）。

### 3.2 resume 决定

```python
class HitlDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    approval_id: str
    decision: Literal["approve", "reject", "cancel"]
    operator: str | None = None
    comment: str | None = None
```

- 内部统一用 `decision` 三值枚举；N-7 的 A/B/C 三案都能映射到它，不逼着先选 HTTP 形状。
- `extra="forbid"`：未知字段直接 422/校验失败，不静默忽略。
- `operator` / `comment` 是客户端自报，**未鉴权、未持久化**；不是审计（§10）。

### 3.3 绑定与校验顺序

| 层 | 校验 | 失败结果 |
|---|---|---|
| HTTP 端点 | 线程存在 → pending 恰好 1 条 → 请求体的 `approval_id` == pending 载荷里的值 | 404 / 409 / 409 |
| 闸门（resume 后） | resume 值能过 `HitlDecision`；blocked 条目仍在；重算 `approval_id` 与决定一致 | `approval.status="invalid"`，不执行，记 error，走 analysis |
| execute_approved | 只按 blocked 条目里的 `tool / call_id / args_raw` 执行；不读 resume 体里的参数 | 契约不符 → 不执行 |

**关键性质：resume 体不能改参数。** 人批准的是 checkpoint 里那一条原始调用；请求体只表达"同意/拒绝/取消"。这样就不存在"批准时看到 stop，执行时变成 start"的 TOCTOU 缺口。

### 3.4 为什么不是 "把整个 state 塞进 payload"

- 载荷越大，checkpoint 和 `MemorySaver` 的序列化成本越高；
- state 里有工具结果、历史、可能的大段文本，没有必要给确认界面看；
- 最小载荷能让"人看到的"与"机器校验的"是同一组字段，减少两套口径。

---

## 4. Resume 语义

### 4.1 `Command`

```python
from langgraph.types import Command

await graph.ainvoke(Command(resume=decision_dict), config)
```

- 单个 pending 时，`resume` 的 dict **原样**成为 `interrupt()` 的返回值（探针 B）。
- 多个 pending 才需要 `{interrupt_id: value}` 的映射（框架 `_loop.py` 的语义）。本设计用 §6 的结构守卫保证每轮最多一个 interrupt；端点如果看到 `len(snapshot.interrupts) != 1`，直接 409/500，不做多中断打包。
- 没有 checkpointer 时，`Command(resume=...)` 无法工作；N-2 的编译期 ValueError 在构图时挡住（§6.5）。

### 4.2 整个节点从头重跑

LangGraph 的 resume 不是"从 `interrupt()` 那一行继续"，而是**从节点第一行重新执行**（1.2.15 文档与探针 A/B 都证实：gate 进入两次）。因此：

1. `confirm_gate` 必须**零副作用**：不读库、不调 Tool、不写外部状态、不打点。
2. 闸门重跑时读到的输入必须与第一次一致：blocked 条目已经由 executor 持久化；`approval_id` 由它确定性计算。
3. 重跑期间 `interrupt()` 第二次被调用时，框架把 resume 值作为返回值给它，而不是再抛一次。

N-3 的边界就是这三条。**任何有副作用的节点都不许调用 `interrupt()`。**

### 4.3 为什么不用 `aupdate_state` 来"批准/取消"

§1 已经证伪：

- 默认 update 会让 pending 从观测层消失，但续跑仍活着 → 端点的 pending 判定与真实恢复能力脱节；
- `as_node="confirm_gate"` 会直接跳过闸门 → 人工确认被绕过；
- 这不是"少一次 invoke"的优化，而是把安全判断建立在两个会打架的信号上。

所以：**取消也是 resume**（`decision="cancel"`），不是 update。没有例外。

### 4.4 恢复失败的形态

| 情况 | 行为 |
|---|---|
| resume 体不是合法 `HitlDecision` | 闸门返回 `approval.status="invalid"`，不执行，记 error，analysis 解释 |
| `approval_id` 不匹配 | 同上；HTTP 端点通常已在恢复前 409 |
| blocked 条目已不在 / 已被执行 | `execute_approved` 不执行，记 error，analysis 解释（防御性检查） |
| 执行工具抛错 | 记 FAILED 条目 + error，approval.status="failed"，analysis 解释 |
| 图在恢复后再次 interrupt | HTTP 端点视为不变量破坏，500；不假装成功（设计保证每轮最多一个） |
| 进程在工具执行后、checkpoint 提交前崩溃 | **可能重复执行**；见 §5.4，不承诺 exactly-once |

---

## 5. Resume 之后去哪

### 5.1 新节点：`execute_approved`

```text
confirm_gate ──(approved)──→ execute_approved ──→ analysis
      └──────(rejected / cancelled / invalid / 无具体调用)──→ analysis
```

`execute_approved` 的职责只有一个：**执行人工批准的那一条 blocked 调用**。

- 不再调用 LLM：模型如果再次被叫醒，可能提出另一条高风险调用，或者把批准过的参数改掉；一次批准只对应一次调用，执行完直接进入 analysis。
- 不回到 executor：`executor` 是"模型决定下一步"的节点；批准后的执行不应再受模型影响。
- 不是"批一个意图、执行任意工具"：批准绑定的是 `tool + call_id + args_raw`，执行侧只认这条。

### 5.2 执行时的授权顺序

顺序不能换，且必须与 executor 共用同一份实现：

```text
approval.status == "approved"
→ 在 this_turn(tool_inputs) 里找到匹配的 blocked 条目（tool / call_id / args_raw）
→ 重算 approval_id，与 approval 记录一致
→ resolve(tool) 仍存在且 risk == "high"
→ 参数仍能过 params_model
→ 按 ToolSpec.deps 注入依赖（session_factory / retriever）
→ 真正调用
→ 追加一条新的 tool_inputs 记录（executed / rejected_args / failed）
```

为什么要共用：如果 `execute_approved` 自己写一份"校验+注入+调用"，approved 路径就成了绕过 executor 的第二条实现，迟早出现"executor 会拦、approved 不拦"的漂移。**校验、依赖注入、结果留痕只允许一份实现**。

### 5.3 错误语义修正：等待确认不是错误

现状 executor 的高风险分支（`app/agent/nodes.py:393-398`）会往 `errors` 里写"工具 X 属高风险，已拒绝执行"。HITL 之后这句话会变成假话：批准后它其实执行了。

本设计建议改成：

```python
entry.update(status=BLOCKED, result="等待人工确认，未执行")
tool_inputs += [entry]
observations += [f"{call.name} 属高风险，已暂停等待人工确认"]
risk_level = "high"
# 不写 errors
```

理由：

- 如果把"等待确认"留在 `errors`，一个**成功批准并执行**的回合会得到 `answer_status="failed"`、`history_status="failed"`——两个判据都在说假话；
- 事后从 `errors` 里删掉那一条，需要字符串匹配/额外标记，脆弱且容易漏；
- 闸门本身不是失败，是"暂停"；真正的失败是未注册工具、参数非法、执行抛错。

保留为 error 的分支：未注册工具、参数不合法、执行失败。

受影响的既有测试（**预期红，且是语义修正，不是顺手改**）：

- `tests/test_tool_calling.py:234-265` `test_registered_high_risk_tool_is_blocked`：不再断言 `errors` 里有"已拒绝执行"，改为断言 blocked 条目、`tool_calls == []`、`factory.calls == 0`、以及 observations 里有"等待人工确认"。
- 该测试仍然保留它的核心价值：证明工具级风险分支存在且不会执行。

### 5.4 幂等与"恰好一次"

- 一次批准只消费一次：`execute_approved` 只在 `approval.status == "approved"` 且 blocked 条目仍在时执行；执行后把 `approval.status` 改为 `executed` / `failed`。
- **不承诺 exactly-once**：如果在"工具真的执行了"与"checkpoint 写入"之间进程崩溃，恢复后可能再次执行。模拟工具无害；真实控制工具必须用 `approval_id` 做幂等键（设备侧或服务侧去重）。
- 模拟工具的返回带 `simulated: True`，并可在返回值里带 `approval_id` 作为演练编号，方便发现重复执行。真实设备接入前必须补幂等设计，不能把这里当生产保证。

---

## 6. 状态机新集合

### 6.1 新边集（14 → 16）

```text
("__start__", "turn_start")
("turn_start", "intent")
("intent", "planner")
("intent", "analysis")
("planner", "risk_check")
("planner", "analysis")
("risk_check", "executor")
("risk_check", "confirm_gate")
("executor", "executor")
("executor", "confirm_gate")
("executor", "analysis")
("confirm_gate", "analysis")
("confirm_gate", "execute_approved")   # 新增
("execute_approved", "analysis")       # 新增
("analysis", "turn_end")
("turn_end", "__end__")
```

- `confirm_gate` 仍是条件边：`analysis`（拒绝/取消/无效/没有具体调用可批准）或 `execute_approved`（批准）。
- `execute_approved` 只有一条出边到 `analysis`，**没有**回 executor 的边。
- **补充约束 #1 改变了拓扑**：非 HITL 图**不建** `execute_approved` 节点，仍是 14 条边；只有挂 checkpointer 的 HITL 图才有 16 条。这样"有没有这个节点"本身就是可断言的自动模式证据，也避免在非 HITL 图里留一个永远不可达的节点。

### 6.2 边集守卫：非 HITL 保留，HITL 新增

| 测试 | 非 HITL | HITL |
|---|---|---|
| `test_state_machine_edges_are_exactly_the_intended_set` | 仍是 14 条精确集合，**保持绿** | 新增 `test_hitl_and_plain_edge_sets_are_exact` 钉 16 条 |
| `test_confirm_gate_has_no_way_back_into_the_executor` | 仍是"闸门只能去 analysis"，**保持绿**；docstring 要明确"这是无 HITL 的图" | 新增 `test_hitl_confirm_gate_only_goes_to_approved_executor_or_analysis`，把旧断言"高风险一旦判定不许再执行"改写为"不能回模型驱动的 executor；批准后只去专用执行节点" |

> Step 1 曾预判这两条会红；补充约束 #1 把 HITL 节点做成条件式后，它们不再红。**这不是把红改绿，而是拓扑变了**：非 HITL 的旧不变量确实仍然成立，HITL 的新不变量由新用例单独钉。

新不变量的准确表述：

1. `confirm_gate` 的目标只能是 `{"analysis", "execute_approved"}`，**永远不能直接回 `executor`**；
2. `execute_approved` 的唯一入边来自 `confirm_gate`；
3. `execute_approved` 的唯一出边到 `analysis`，**不能回 `executor`**；
4. 执行的是"被批准的那一条"，不是模型下一轮想调的东西。

这样保留了原测试真正想守的东西（确认后不能回到模型驱动的执行循环），同时承认 HITL 带来的"批准后执行一次"。

### 6.3 新路由与状态字段

```python
def route_after_confirm_gate(state: AgentState) -> str:
    approval = state.get("approval") or {}
    return "execute_approved" if approval.get("status") == "approved" else "analysis"
```

`AgentState` 增加一个每轮字段：

```python
approval: dict | None
```

`approval` 的形状（per-turn，不是审计）：

```json
{
  "approval_id": "...",
  "tool": "simulated_device_control",
  "call_id": "call_abc123",
  "args_raw": "{\"device_id\": 3, \"action\": \"stop\"}",
  "decision": "approve",
  "status": "approved | executed | failed | rejected | cancelled | invalid",
  "operator": "u1",
  "comment": "..."
}
```

- `new_agent_state` 初始化为 `None`；
- `turn_start` 必须把它重置为 `None`（**会撞 `_TURN_START_FIELDS`，预期红一次**）；
- 它不是审计日志：进程重启/线程结束后就没了，`operator` 也未验证（§10）。

### 6.4 `tool_inputs` 的"唯一写入方"守卫要显式放宽

`tests/test_state_contract.py` 的 `test_each_shared_channel_has_exactly_its_authorized_writers` 现在断言 `tool_inputs` 的写入方清单；`execute_approved` 必须追加执行记录，所以**必然**出现第二个写入方。

处理方式（不能静默补列表）：

1. 把该用例从"每键恰好一个写入方"改成"每键恰好**授权的**写入方"：
   - `turn_boundaries`：`make_turn_start_node`
   - `tool_inputs`：`make_executor_node` + `make_execute_approved_node`
   - `history`：`make_turn_end_node`
2. 把 `make_execute_approved_node` 加进 `_NODE_FACTORY_NAMES`；
3. **加一条覆盖守卫**：断言扫描列表里确实包含 `make_execute_approved_node`。否则新工厂不在扫描面里，第二个写入方永远不会被发现——这正是"空集合假绿"的形状。
4. 把 `make_execute_approved_node` 加进 `test_appending_nodes_read_old_values_first` 的参数化列表（它写 `tool_inputs / observations / errors / tool_calls`，必须先 `_restated` 读旧值），同样加一条"参数化列表确实包含它"的覆盖断言。

为什么两个写入方不会重新引入原来的问题：两者都是**只追加**（先读旧值再 `+`），且 `execute_approved` 只写"已批准的那一次"；没有第三个写入方，也没有覆盖式写法。

追加还是改写 blocked 条目：

- **追加一条新条目**（保持 blocked 条目原样）。这样"曾被闸门拦住"这件事在 `tool_inputs` 里仍有痕迹；代价是同一 `call_id` 会出现两次（一次 blocked、一次 executed），而 `call_id` 配对本来就是 D-2 的已知缺口。
- 不改写 blocked 条目：改写会抹掉"拦住过"的证据，且需要原地替换 dict，容易和"只追加"的纪律冲突。
- 本设计选**追加**；它不是审计系统，别把 `tool_inputs` 当完整历史账本（§10）。

### 6.5 构图开关与 N-2 的编译期 ValueError

```python
def build_agent_graph(
    *,
    llm,
    session_factory,
    model=None,
    checkpointer=None,
    retriever_provider=None,
    hitl: bool | None = None,
) -> CompiledStateGraph:
    enable_hitl = (checkpointer is not None) if hitl is None else hitl
    if enable_hitl and checkpointer is None:
        raise ValueError("HITL 需要 checkpointer：interrupt() 的恢复依赖 checkpoint；无 checkpointer 会得到一个不可恢复的暂停")
    gate = make_hitl_confirm_gate_node() if enable_hitl else make_confirm_gate_node()
    ...
```

- **默认 `hitl=None` = 自动**：有 checkpointer 就启用 HITL，没有就用原来那个"只拦停、不暂停"的 gate。
- 这样 Step 0 说的 46 个测试调用点**不用补 checkpointer**：它们拿到的是"不带 interrupt 的图"，行为与今天一致。
- 生产 `app/api/deps.py:109-120` 已经挂了 `MemorySaver`，所以 HTTP 路径自动启用 HITL。
- 跨轮评测（`evals/runner.py:706-735`）也挂 saver，自动启用；单轮评测（`:1513-1517`）不挂，保持旧 gate。
- `hitl=True` + 无 checkpointer 才会抛 `ValueError`；这条要有一条能失败的测试。
- 这不是"给 46 个调用点加一个必填参数"：默认值让旧调用点零改动，风险由 §6.2/§6.4 的结构守卫和 N-2 的 ValueError 兜住。

两个 gate 工厂：

| 工厂 | 是否调用 `interrupt()` | 用在哪 |
|---|---|---|
| `make_confirm_gate_node()` | 0 处 | 无 checkpointer 的旧图；行为不变 |
| `make_hitl_confirm_gate_node()` | **恰好 1 处**（N-8） | 有 checkpointer 的图；暂停/恢复 |

N-8 的 AST 守卫扫描 `app/agent/` 全部模块，断言：

- `make_hitl_confirm_gate_node` 里 `interrupt(...)` 恰好 1 处；
- 全目录其它地方 0 处；
- 有牙测试：喂一段含 2 处 `interrupt()` 的假源码，必须报 2；喂 0 处必须报 0。
- 同时断言扫描到了 `nodes.py`（文件数 > 0），防止扫空目录的假绿。

---

## 7. HTTP 三案

### 7.1 三案共同规则

| 规则 | 内容 |
|---|---|
| pending 真相 | 只读 `snapshot.interrupts`，断言恰好 1 条；不读 `next`（§1） |
| chat 时有 pending | **409**，不调用图；否则 D 探针里"新消息顶掉 pending"会重演 |
| confirm 时无 pending | **409**（N-4 选 B） |
| approval_id 不匹配 | **409**，不恢复 |
| 线程不存在 | **404**（沿用 Day 11 的 NotFoundError） |
| 请求体不合法 | **422**（FastAPI/Pydantic） |
| 会话级锁 | **Day 13 时不做**（N-4）；**Day 17 已加**：生产 PostgresSaver 下 confirm/cancel 用事务级 advisory lock，抢锁失败 **409** `confirmation_in_progress`；chat 不锁（G3-5） |
| 鉴权 | **今天没有**；thread_id 就是批准凭据（N-6），见 §10 |
| 取消 | 必须是 resume（`decision="cancel"`），不是 `aupdate_state` |

### 7.2 H1 / H2 / H3

| 案 | 端点 | pending 明细在哪 | 优点 | 代价 |
|---|---|---|---|---|
| **H1（裁定）** | `POST /agent/chat` + `POST /agent/confirm` + `POST /agent/cancel`（N-7 B） | chat 的 200 响应里带 `pending_confirmation`；chat 409 的 body 也带一份（响应丢失后可恢复） | 一次往返拿到全部信息；取消是一等操作；精确键守卫红一次（符合 N-5 的预期） | 响应体变大；409 body 的结构要单独测；三个端点 |
| **H2** | `POST /agent/chat` + `GET /agent/pending/{thread_id}` + `POST /agent/confirm` | 单独的 GET | 恢复/刷新最干净；chat 响应不变 | 多一个端点、多一次往返；GET 也要做 404/409 |
| **H3** | 只用 `POST /agent/chat`，body 里带 `confirm` 字段 | 同 H1 | 路由最少 | "发新消息"和"恢复旧暂停"混在一个入口；校验分支复杂；容易误把消息当成确认 |

裁定 H1：pending 明细已经在 checkpoint 里，没有必要为它再开一个 GET；409 body 带上明细就解决了响应丢失的恢复问题。N-7 同时裁定 B，所以 confirm 之外再有一个显式的 `/agent/cancel`；它不是第四条恢复通道，而是把 `decision="cancel"` 包一层语义清楚的 HTTP 形状。

### 7.3 H1 的请求/响应

**chat 正常 / pending：**

```json
// 200，正常
{
  "thread_id": "…",
  "answer": "结论：…",
  "answer_status": "ok",
  "errors": [],
  "pending_confirmation": null
}

// 200，暂停
{
  "thread_id": "…",
  "answer": null,
  "answer_status": "pending_confirmation",
  "errors": [],
  "pending_confirmation": {
    "approval_id": "9f2c…",
    "tool": "simulated_device_control",
    "args": {"device_id": 3, "action": "stop"},
    "summary": "高风险操作 simulated_device_control，参数 {…}"
  }
}

// 409，线程已有 pending：body 带上同一份 pending_confirmation 供恢复
{
  "detail": {
    "code": "confirmation_pending",
    "pending_confirmation": { "…": "同 200 pending 的结构" }
  }
}
```

**confirm / cancel（H1 + N-7 B）：**

```json
// POST /agent/confirm
{
  "thread_id": "…",
  "approval_id": "9f2c…",
  "approved": true,
  "operator": "u1",
  "comment": "同意演练"
}

// POST /agent/cancel
{
  "thread_id": "…",
  "approval_id": "9f2c…",
  "reason": "演练取消"
}
```

响应：与正常 chat 相同的 `AgentChatResponse`（`pending_confirmation=null`，`answer_status` 为 `ok` / `failed`）。

### 7.4 端点内部顺序（H1 + N-4 B）

```text
POST /chat
  1. thread_id 存在？          否 → 404
  2. snapshot.interrupts 非空？ 是 → 409 + pending 明细（不 invoke）
  3. graph.ainvoke(...)
  4. snapshot = aget_state；interrupts 非空？
       是 → 200 pending_confirmation
       否 → 200 ok/failed
```

```text
POST /confirm
  1. thread_id 存在？                    否 → 404
  2. len(snapshot.interrupts) == 1？      否 → 409（0 = 没有待确认；>1 = 不变量破坏）
  3. body.approval_id == pending.approval_id？ 否 → 409
  4. Command(resume=decision) 恢复
  5. snapshot = aget_state；interrupts 仍非空？ 是 → 500（设计保证不会）
  6. 返回正常 AgentChatResponse
```

**会话级锁（Day 17 更新）**：第 2–4 步仍不是原子的。Day 17 起，生产 `AsyncPostgresSaver` 下在第 2 步之前用事务级 advisory lock 串行化同一 thread；并发 confirm 只有一个能进入 2–4，另一个立即 409 `confirmation_in_progress`。`/chat` 不持锁，chat+confirm 竞态仍登记为 G3-5。

---

## 8. `answer_status` 新值

### 8.1 新增值

```python
answer_status: Literal["ok", "failed", "pending_confirmation"]
```

- `pending_confirmation` = 本轮暂停在人工确认，**不是失败**；
- `ok` / `failed` 的判据不变：answer 非空且本轮 errors 为空 → ok，否则 failed；
- confirm 恢复后的响应不再出现 `pending_confirmation`（如果出现，说明不变量破坏，500）。

### 8.2 会撞的精确键守卫（预期红一次）

`tests/test_api_agent.py:76-87`：

```python
assert set(body) == {"thread_id", "answer", "answer_status", "errors"}
```

H1 要加顶层字段 `pending_confirmation`，这行会红。**这是预期红，不是要删掉守卫**。Step 2 要：

1. 把期望集合改成五项；
2. 加一条 pending 响应测试，断言 `answer is None`、`answer_status == "pending_confirmation"`、`pending_confirmation` 的键集合恰好是 `{approval_id, tool, args, summary}`；
3. 保留"精确集合"这个断言方式，防止响应形状悄悄漂移。

> 如果最终选 H2，chat 响应不加字段，这条守卫不会红；N-5 的"撞精确键守卫"就只剩 Literal 的变化。设计上更愿意让这条守卫红一次，因为 pending 明细必须有一个稳定的契约。

### 8.3 会撞的假图

`tests/test_api_agent.py:197-221` 的 `_FakeGraph.aget_state` 只返回 `values`。chat 端点新增 `snapshot.interrupts` 访问后会 `AttributeError`。Step 2 要给假图补 `interrupts=()`（正常态），另加一个 pending 假图用例。这是测试夹具的预期改动，不是生产代码的漏洞。

### 8.4 pending 时不许回上一轮的旧答案

`turn_start` 不重置 `final_answer`。如果第二轮暂停，`out["final_answer"]` 可能还是第一轮的答案；端点如果照抄 `out.get("final_answer")`，会把旧答案当成这一轮的 pending 响应返回。

规则：**pending 分支强制 `answer=None`**，只从 `snapshot.interrupts[0].value` 构造 `pending_confirmation`。测试要覆盖"第一轮有答案、第二轮暂停"这种跨轮场景。

### 8.5 分析提示词要跟着改

`ANALYSIS_SYSTEM_PROMPT` 现在写着"涉及停机、开机、改阈值类请求时，说明该操作需要人工确认，本 Agent 不会执行"。HITL 批准后会执行模拟工具，这句话就不准确了。Step 2 要改成：

- 先看 observations 里有没有"人工确认已通过 / 未通过 / 已取消"的记录；
- 没有确认记录 → 说明需要确认、本轮未执行；
- 有确认记录 → 说明这是**模拟操作**，并明确"未操作真实设备"（工具返回 `simulated: true` 时必须披露，和 RAG 的 `synthetic: true` 同一条纪律）。

---

## 9. N-7 裁定：B（显式取消端点）

| 案 | 形状 | 取消怎么表达 | 为什么没选 / 选 |
|---|---|---|---|
| A | `POST /agent/confirm`，body 用 `approved: bool` | 拒绝 = `approved=false`；没有"取消"这个独立语义 | "我不批准"和"我不想继续了"混在一个布尔里；UI/日志无法区分 |
| **B（裁定）** | A + `POST /agent/cancel` | 独立端点，body 带 `thread_id + approval_id (+ reason)` | 语义清楚；取消是一等操作；以后加审计/通知有明确挂点 |
| C | 只保留 `POST /agent/confirm`，body 用 `decision: "approve" \| "reject" \| "cancel"` | 同一端点里的枚举值 | "confirm"这个端点名做 cancel 有点拧；客户端要理解枚举 |

**三案共同的硬约束（B 也遵守）**：

1. 取消必须是 `Command(resume={"decision": "cancel", ...})`，**不是** `aupdate_state`（§1/§4.3）；
2. 都要校验 `approval_id`，没有 pending / 不匹配都 409；
3. Day 17 起在 PostgresSaver 下都由事务级 advisory lock 串行化（chat 不锁，见 G3-5）；
4. 都不做鉴权，thread_id 就是凭据（N-6）。

内部 `HitlDecision.decision` 覆盖 `approve / reject / cancel`；B 的实现只是把 `cancel` 包装成一个显式 HTTP 端点，恢复路径与 confirm 共用。

---

## 10. 未覆盖项 / 已知缺口（别让 HITL 看起来"安全可用"）

| # | 缺口 | 现状 | 触发条件 / 归属 |
|---|---|---|---|
| G-1 | **没有鉴权**：thread_id 从"会话凭据"升级为"高风险操作批准凭据"；拿到它的人就能批准 | 只有随机 uuid4 的不可猜测性，没有身份验证 | **真实部署前必须先有鉴权**（N-6）；Phase 9/10 |
| G-2 | **没有"谁批的、批了什么、什么时候"的持久载体** | `approval` 只在 MemorySaver 的当前回合里；`operator/comment` 客户端自报、未验证、未落库 | 审计/合规需求出现时；Phase 9/10。当前不得声称 HITL 有审计 |
| G-3 | ~~没有会话级锁~~ | **部分闭合（Day 17）**：生产 `AsyncPostgresSaver` 下 confirm/cancel 用事务级 advisory lock 串行化，抢锁失败 409 `confirmation_in_progress`；`/chat` 仍不锁 | 多客户端同时确认同一 thread 已处理；chat+confirm 竞态见 G3-5 |
| G3-5 | **chat 与 confirm/cancel 的竞态**：`/chat` 不持会话锁，chat 与 confirm 并发可能覆盖/交错 pending 状态 | 服务端不保证“先聊再批”的跨请求时序原子性 | 多客户端/多 worker 同时发 chat 与 confirm 时；多 worker 部署前需把 turn 级串行化统一到三条路径 |
| G-4 | ~~MemorySaver 不持久~~ | **已闭合（M-9）**：生产 `AsyncPostgresSaver`，pending/history 跨进程恢复；测试默认仍 `MemorySaver` | 多进程/重启恢复已处理；多 worker 并发另见 G-3/G3-5 |
| G-5 | **不是 exactly-once** | 工具执行后、checkpoint 提交前崩溃可能重复执行 | 接入真实控制工具前；必须用 approval_id 做幂等键 |
| G-6 | ~~意图级高风险没有具体调用可批准~~ | **已闭合（Day 15 D-3）**：`device_control` 走“提案→pending→确认→模拟执行”；`threshold_change` 仍只拦停 | 真实设备控制仍未实现（G-10） |
| G-7 | **评测无法人工批准** | 跨轮评测图有 saver → HITL gate；高风险工具调用会 interrupt，`_form_gate` 判形态破坏 | 评测加入高风险工具调用时；需要自动决定桩或独立 harness |
| G-8 | **没有 TTL / 清理** | pending 永久留在 MemorySaver | 线程长期不确认时；Phase 9/10 |
| G-9 | **404 vs 409 是枚举口** | 不存在的 thread 404，存在但无 pending 409 | 当成安全边界之前；与 G-1 一起 |
| G-10 | **模拟工具不是真实控制** | 只读设备档案 + 返回 simulated，不写库、不下发指令 | 接入真实设备时；必须另做服务层/设备侧安全 |
| G-11 | **同一轮多条 blocked 调用只批第一条** | 其余不执行、不重试，回合结束 | 模型一次提出多条高风险调用时；先拆请求 |
| G-12 | **LangGraph 版本耦合** | 1.2.15 的 resume/整节点重跑/中断语义是实测的；升级可能变 | 升级 LangGraph 时；N-9 语义回归测试会红 |

**特别声明**：本设计交付的是"暂停→确认→执行"的**结构**，不是"安全可用的生产 HITL"。G-1/G-2 未闭合前，不能对用户说"高风险操作已经安全了"。

---

## 11. Step 2（实现）的红测试与结果

Step 2 已按"先红后修"实现：先让 `tests/test_hitl.py` 在缺 `resume_agent` / 新工厂时
收集失败，再补实现。下面是实际清单与结果。

### 11.1 新增测试

1. **N-9 语义回归**（一次性 tiny graph）：`aupdate_state` 后 `interrupts` 空但 resume 仍可达；`as_node` 跳过 gate；无 checkpointer 停住不可恢复。测试名要写明"这是框架语义探针，升级 LangGraph 时重看"。
2. **模拟工具单测**：参数边界；返回 `simulated: True` + note；设备不存在 → DeviceNotFoundError；不写库。
3. **未确认不执行**：MemorySaver 图，低风险 intent + mock 调用 → `snapshot.interrupts` 1 条、工具未执行、无 DB 会话（ForbiddenSessionFactory）。
4. **确认后执行**：resume approve → 工具真的读了设备档案、返回 simulated、analysis 得到观测、`history` +1。本轮 HITL 测试用假 session + monkeypatch 的 `device_service.get_device_or_raise`（DB-free）；真实 DB 上的模拟工具执行不单独加用例，`Tool → Service` 的读路径由既有设备工具测试覆盖。
5. **拒绝后不执行**：resume reject → 工具 0 次、analysis 说明、`history` +1。
6. **取消**：如果 N-7 选 B/C，同上但 decision=cancel。
7. **approval_id 不匹配**：不执行、error、analysis 说明、answer_status failed。
8. **未注册工具不可批准**：有 checkpointer 也不 interrupt；仍然只拦停。
9. **意图级高风险无具体调用**：有 checkpointer 也不 interrupt；保持 H1/H2 语义。
10. **无 checkpointer 默认图**：mock 调用不产生 `__interrupt__`，旧 gate 行为；46 个调用点回归。
11. **`hitl=True` + 无 checkpointer**：`ValueError`，消息提到 checkpointer。
12. **AST 守卫**：
    - `make_hitl_confirm_gate_node` 里 `interrupt()` 恰好 1 处，全 `app/agent/` 其它 0 处；
    - `aupdate_state` / `update_state` 在 `app/` 恰好 0 处；
    - 两条都有有牙测试 + 扫描面非空断言。
13. **写入方守卫**：`tool_inputs` 两个授权写入方；扫描列表包含 `make_execute_approved_node`；`_APPEND_FIELDS` 参数化包含它。
14. **`turn_start` 重置**：`approval` 进重置清单；跨轮不继承。
15. **HTTP**：
    - chat pending → 200 + `answer_status=pending_confirmation` + `answer=null`；
    - chat pending 时再发消息 → 409；
    - confirm 无 pending → 409；
    - confirm approval_id 不匹配 → 409；
    - confirm 成功 → 200 ok，history +1；
    - confirm 拒绝 → 200，工具未执行；
    - 重复 confirm → 409；
    - 第一轮有答案、第二轮 pending → 不返回旧答案；
    - 精确键集合（若 H1）。

### 11.2 既有测试的实际变化

| 测试 | 实际结果 | 处理 |
|---|---|---|
| `test_state_machine_edges_are_exactly_the_intended_set` | **未红**：非 HITL 图仍是 14 条（补充约束 #1） | 保留；新增 HITL 16 条边集测试 |
| `test_confirm_gate_has_no_way_back_into_the_executor` | **未红**：非 HITL 图确实仍只能去 analysis | 保留并明确"这是无 HITL 的图"；新增 HITL 版重写"不许再执行"为"不能回 executor，批准后只去专用执行节点" |
| `test_each_shared_channel_has_exactly_one_writer[tool_inputs]` | **红**：`execute_approved` 是第二写入方 | 放宽为两个授权写入方；新增 `test_writer_guard_covers_approved_executor` |
| `test_turn_start_returns_exactly_the_reset_list` | **红**：新增 `approval` | 加入重置清单 |
| `test_high_risk_intents_have_no_registered_tool` | **红**：mock 是注册的高风险工具 | **重写并改名**：高风险集合恰好是 mock；intent-level 仍无真实控制工具 |
| `test_registered_high_risk_tool_is_blocked` | **红**："等待确认"不再写 errors | 改为断言 blocked 条目 + observation + 零调用 |
| `test_route_table_is_exactly_as_declared` | **清单外红**：N-7 B + H1 新增 `/agent/confirm`、`/agent/cancel`；PG 恢复后**通过** | 更新精确路由集与 docstring；8 条路由逐条见 §11.2.1 |
| `test_api_agent.py:83` 精确响应键 | 已改成五项；PG 恢复后**通过** | 五项 + pending 契约；另加 DB-free 的 `test_agent_chat_response_declares_exactly_five_fields` |
| `_FakeGraph.aget_state` | 需要 `.interrupts`，已补 | `SimpleNamespace(values=..., interrupts=())` |
| `test_appending_nodes_read_old_values_first` 参数化 | 本身**不会红**（新工厂不在扫描面 = 假绿） | 加 `make_hitl_confirm_gate_node` / `make_execute_approved_node` + `test_append_guard_covers_both_tool_inputs_writers` |

### 11.2.1 实际验证结果（2026-10-23，PostgreSQL 恢复后）

| 命令 | 结果 |
|---|---|
| `pytest tests/test_hitl.py -q` | **36 passed** |
| `pytest -q`（全量，PG 可用） | **432 passed, 0 failed, 0 skipped** |
| `pytest -q`（环境受限阶段，PG 未启动） | 295 passed, 133 errors, 0 failed（仅作过程记录） |
| 改前基线（同一受限环境） | 259 passed, 133 errors |

恢复 PG 后，四条核心断言逐条通过：

1. `test_turn_start_resets_per_turn_fields_and_keeps_accumulated_ones` —— `approval` 被
   `turn_start` 重置，上一轮的确认记录不跨轮继承。
2. `test_executor_entry_matches_declared_contract` —— executor 经共用
   `_execute_tool_call` 产出的条目键集合等于 `TOOL_INPUT_KEYS` 六键。
3. `test_new_session_returns_thread_id_and_ok_answer`（`tests/test_api_agent.py:83`）——
   响应顶层精确五项：`thread_id / answer / answer_status / errors / pending_confirmation`。
4. `test_route_table_is_exactly_as_declared` —— 8 条 OpenAPI 路由逐条：
   `/health`、`/api/v1/devices`、`/api/v1/devices/{device_id}`、
   `/api/v1/devices/{device_id}/history`、`/api/v1/devices/{device_id}/health-summary`、
   `/api/v1/agent/chat`、`/api/v1/agent/confirm`、`/api/v1/agent/cancel`。

**HTTP 冒烟（2026-10-23，2 次请求）**：真实 uvicorn + HTTP 端点，桩 LLM + 假 session，
0 真机 API、0 DB。chat → `200 pending_confirmation / answer=null / errors=[] /
pending 四键`；confirm → `200 ok / answer 含模拟说明 / pending=null /
snapshot.history 长度 1`；analysis prompt 含 `simulated`、`dispatched_to_device`、
`SIM-001`。第 3 次 confirm 未跑；409 由 `test_http_confirm_approve_completes_and_duplicate_returns_409`、
`test_http_confirm_without_pending_returns_409`、
`test_http_confirm_wrong_approval_id_returns_409` 与
`test_http_chat_with_pending_returns_409_and_keeps_pending` 覆盖。

### 11.2.2 用户验收要求的四个补强守卫

| # | 要求 | 实现 / 测试 |
|---|---|---|
| 1 | AST 测试如果只证明"出现了两次"，不证明条目形状 | AST 测试保留但 docstring 明确"只证明两个调用点"；新增行为测试 `test_executor_and_approved_executor_emit_same_entry_shape`：真跑 executor 与 execute_approved 两条路径，比较条目键集合与值类型，均等于 `TOOL_INPUT_KEYS` 六键 |
| 2 | `answer_status` 精确键守卫改在哪 | `tests/test_api_agent.py:83` 已改成五项；PG 后通过；另加 DB-free 的 `test_agent_chat_response_declares_exactly_five_fields` 锁模型字段与 `answer_status` 三值 |
| 3 | `route_after_confirm_gate` 两个分支都要测 | `test_route_after_confirm_gate_approve_goes_to_execute_approved` + `test_route_after_confirm_gate_reject_and_cancel_go_to_analysis`（含 invalid / None） |
| 4 | `hitl=None` 两个拓扑都要有守卫 | `test_auto_mode_with_checkpointer_has_execute_approved` + `test_auto_mode_without_checkpointer_has_no_execute_approved` |

### 11.3 不改的东西

- `TOOL_INPUT_KEYS` 六字段：新执行条目仍然六字段，不新增 `approval_id` 字段；
- `history` 条目三字段；
- `this_turn` / `turn_boundaries` 的切片纪律；
- `risk_check` 的位置（除非 D-3 另行裁定）；
- `MAX_TOOL_ROUNDS` 与 stall 判据；
- 46 个测试调用点的构图签名（默认 `hitl=None`）。

---

## 12. 裁定与 Step 2 实施记录

### 12.1 已裁定并实施

| 编号 | 裁定 | 实施 |
|---|---|---|
| **N-7** | **B：显式取消端点** | `POST /api/v1/agent/cancel`；内部仍是 `Command(resume={"decision":"cancel"})` |
| **D-1** | **H1**：chat 内联 pending + confirm | 200 `pending_confirmation`；chat 409 body 也带明细 |
| **D-2** | 采纳："等待确认"不是错误 | executor 高风险分支只写 blocked 条目 + observation；errors 为空 |
| **D-3** | **本批不改**，登记 G-6 | `route_after_risk_check` 原样未动；README 写清"工具级 HITL，不是意图级主场景" |
| **D-4** | 采纳 + 两个约束 | `tool_inputs` 两个授权写入方；覆盖守卫；两者都只追加（`_restated` + `+`） |

### 12.2 四条补充约束

| # | 约束 | 实施 / 测试 |
|---|---|---|
| 1 | `hitl=None` 自动模式要有测试：有 checkpointer 时 `execute_approved` 在，没有时不在 | 两个独立守卫：`test_auto_mode_with_checkpointer_has_execute_approved` + `test_auto_mode_without_checkpointer_has_no_execute_approved` |
| 2 | executor 与 execute_approved 共用校验逻辑 | 抽出模块级 `_execute_tool_call`；AST 测试只钉两个调用点，行为测试 `test_executor_and_approved_executor_emit_same_entry_shape` 比较两条路径的六键形状与值类型 |
| 3 | `approval_id` 的 `args_raw` 必须来自持久化 blocked 条目 | `_build_pending_payload` 只读 blocked 条目；`test_hitl_payload_approval_id_comes_from_persisted_blocked_args` 另证"换一组 args 算出的 id 会被拒" |
| 4 | G-7 写进已知缺口 | `docs/development-log.md` Day 13 节（完整缺口表在该文「已知缺口汇总」）；"评测集加高风险 case 前必须先解决自动批准桩" |

### 12.3 仍未闭合

- **D-3 / G-6**：意图级 `device_control` 今天不进 executor，没有具体调用可批准；
  用户说"停机 3 号"仍然只得到拦停说明。改路由会动 `route_after_risk_check`，
  需要另行裁定。
- G-1（鉴权）、G-2（审计载体）、G-3（并发锁）、G-4（MemorySaver 持久化）、
  G-5（exactly-once）、G-7（评测自动批准）、G-8（TTL）等见 §10。
  **Day 17 更新**：G-3 的 confirm/cancel 路径已由 advisory lock 闭合（chat+confirm 竞态另见 G3-5）；
  G-4 已由 M-9 闭合、G-6 已由 Day 15 D-3 闭合。上面这行保留为 Day 13 时点。
- **全量已绿**：PostgreSQL 恢复后 **432 passed, 0 failed, 0 skipped**；环境受限阶段的
  295 passed / 133 errors 仅作过程记录。HTTP 冒烟已通过（2 请求、桩 LLM、0 真机）；
  已 push 到 origin/main。

### 12.4 清单外差异（必须单列）

1. **`test_route_table_is_exactly_as_declared` 红了**：N-7 B + H1 新增
   `/api/v1/agent/confirm`、`/api/v1/agent/cancel`。这条不在 Step 1 的预期红清单里，
   是裁定带来的端点；已更新精确路由集与 docstring。
2. **两条边集守卫没有红**：补充约束 #1 让非 HITL 图不建 `execute_approved`，
   14 条边原样保留；HITL 的 16 条边由新测试钉。Step 1 的"本批会红"预判因此失效，
   这不是放宽断言，而是拓扑按补充约束改了。
3. **DB-blocked 的三条核心断言已在 PG 恢复后单列通过**：
   `test_turn_start_resets_...`（approval 重置）、
   `test_state_contract.py::test_executor_entry_matches_declared_contract`（六键形状）、
   `tests/test_api_agent.py:83`（精确五项）。路由表 8 条也逐条通过。环境受限阶段
   它们只是 fixture error，不是断言失败。

---

## 附录 A：N-9 探针的压缩原始输出

```text
langgraph version: 1.2.15

A INVOKE1: {'log': [], 'stage': 'start', '__interrupt__': [Interrupt(value={'type': 'hitl_decision', 'question': 'approve?'}, id='cb3b0208526f0fb1c146c23df4055caa', response_schema=None)]}
A STATE1 next= ('gate',) interrupts= [('cb3b0208526f0fb1c146c23df4055caa', {'type': 'hitl_decision', 'question': 'approve?'})] values= {'log': [], 'stage': 'start'}
A UPDATE: ok
A STATE2 next= ('gate',) interrupts= [] values= {'log': [], 'stage': 'patched-by-update'}
A RESUME after update: {'log': ["resumed:{'approved': True}", 'after'], 'stage': 'after'}
A enters after resume: 2

B STATE1 next= ('gate',) interrupts= [('1ff775ca40dc68c9d4bcb50497dcde69', {'type': 'hitl_decision', 'question': 'approve?'})]
B RESUME dict: {'log': ["resumed:{'type': 'hitl_decision', 'approved': True, 'operator': 'u1'}", 'after'], 'stage': 'after'}
B enters after resume: 2
B STATE2 next= () interrupts= () values= {'log': [...], 'stage': 'after'}

C UPDATE as_node=gate: ok
C STATE next= ('after',) interrupts= [] values= {'log': [], 'stage': 'patched-as-gate'}
C RESUME after as_node update: {'log': ['after'], 'stage': 'after'}

D new plain input on interrupted thread -> {'log': [], 'stage': 'second', '__interrupt__': [Interrupt(value={'type': 'hitl', 'q': 'approve?'}, id='81532...', response_schema=None)]}
D STATE next= ('gate',) interrupts= [('81532...', {'type': 'hitl', 'q': 'approve?'})] values= {'log': [], 'stage': 'second'}

E second resume -> {'log': ["resumed:{'approved': True}", 'after'], 'stage': 'after'}   # 没有报错，但不代表幂等

F no-checkpointer interrupt -> {'log': [], 'stage': 'start', '__interrupt__': [Interrupt(...)]}
F after 节点没有执行（输出里没有 'after'）

G before tasks: [('gate', True, None)]
G after  tasks: [('gate', False, None)] next= ('gate',) interrupts= ()
```

## 附录 B：相关代码位置（设计引用）

> 下表行号是 **Step 1 设计时**的位置；Step 2 实装后部分行号已变，精确位置以代码与
> `README` 的当前树为准。这里保留的是设计时的对照关系，不是实时行号。

| 位置 | 现状 |
|---|---|
| `app/agent/nodes.py:200-222` | 现有 `confirm_gate`：只留拦停说明，不调用 Tool、不写数据 |
| `app/agent/nodes.py:393-398` | executor 的高风险工具分支：写 blocked + errors，`risk_level="high"` |
| `app/agent/nodes.py:516-517` | `route_after_risk_check`：high → confirm_gate |
| `app/agent/graph.py:104-118` | 现有条件边与 `confirm_gate → analysis` |
| `app/api/routes/agent.py:21-45` | chat 端点；`answer_status` 只有 ok/failed |
| `app/api/deps.py:64/109-120` | 进程级 `MemorySaver` + 构图（HITL 自动启用的前提） |
| `app/schemas/agent.py:24-32` | `AgentChatResponse` 四字段 |
| `tests/test_tool_calling.py:534-567` | 边集精确集合 + "闸门不能回 executor" |
| `tests/test_state_contract.py:305/345/383-412` | 追加写守卫、turn_start 重置清单、写入方守卫 |
| `tests/test_agent_graph.py:352-372` | 高风险意图无注册工具（会被 mock 打破） |
| `tests/test_api_agent.py:76-87/197-221` | 精确响应键、`_FakeGraph` |
| `evals/runner.py:706-735/1513-1517` | 跨轮有 saver（HITL 开）、单轮无 saver（HITL 关） |

## 附录 C：LangGraph 1.2.15 的语义依据

- `interrupt(value, *, response_schema=None) -> Any`：`langgraph/types.py:895-905`。
- 恢复时整节点从头重跑：`langgraph/types.py:917-918`（docstring 原文："The graph resumes from the start of the node, re-executing all logic"）。
- 单个 pending 的 resume 值原样送入；多个 pending 才需要按 interrupt id 打包：`langgraph/_loop.py:999-1026`。
- 无 checkpointer 时无法恢复：本文件附录 A 的 F 探针；`Command(resume=...)` 的 RuntimeError 路径见 `langgraph/_loop.py:995-997`。
- `interrupt()` 抛 `GraphInterrupt`；`NodeInterrupt` 是 0.x 的旧名：`langgraph/errors.py:103-127`。
- `Command` 数据类（`resume` 字段等）：`langgraph/types.py:832-858`。
- 本项目使用 `from langgraph.types import interrupt, Command`；当前环境未安装 `langchain`，不要用 `langchain` 的 prebuilt interrupt。

> 版本升级时：先跑 §11.1 的 N-9 语义回归与 `aupdate_state` AST 守卫；任何一条变红都说明恢复语义变了，必须先重读框架再改设计。
