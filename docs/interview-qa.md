# Agent 应用工程师面经题库（SmartOps-Agent 映射版）

> 用法：先背 ★★★ 的题，再用每题下面的「追问」自测；★★ 能说骨架；★ 知道名词即可。
> 当前基线与关键数字只引用 [number-lockdown.md](number-lockdown.md)；故事里的历史测试数标注为“当日值”。
> 项目故事细节见 [interview-notes.md](interview-notes.md)。
> 纪律：演示级就说演示级；缺口主动交代；不背没有验证过的数字。

## 0. 10 天冲刺计划（1-2 周版）

| 天 | 内容 | 验收 |
|---|---|---|
| D1 | 开场三件套 + A1–A3 | 1 分钟介绍能录下来不卡壳 |
| D2 | A4–A6 + B1–B2 | 能画出请求链路，能解释“不是固定顺序” |
| D3 | B3–B5 + C1–C2 | 能说清三层循环上限、State 契约 |
| D4 | C3–C6 | 能说清注册表、HITL、MCP 边界 |
| D5 | D1–D6 | 能说清 RAG 全流程、48 块、92.9/60.7 |
| D6 | E1–E4 + F1–F3 | 能说清记忆三层验证、N-9 |
| D7 | F4–F6 + G1–G2 | 能说清评测分层、并发确认 |
| D8 | G3–G7 + H1–H4 | 能说清数字来源、Docker 三个坑 |
| D9 | 模拟面试 1（项目 + Agent + RAG） | 每题结论先行，追问不慌 |
| D10 | 模拟面试 2（全真）+ 补薄弱 | 录音复盘，改掉 3 个口头禅 |

**每天方法**：3 道题，先看“面试官想听什么”，再合上文档口述 60 秒，最后看追问自测。卡住的题做标记，第二天先复习标记题。

---

## 1. 开场三件套

### 1.1 一句话（10 秒）

“我做了一个企业设备运维 Agent：用户用自然语言查设备、查手册、查工单；高风险操作会停下来等人工确认；技术栈是 FastAPI + LangGraph + PostgreSQL，562 条测试。”

### 1.2 一分钟版（★★★）

“这个项目叫 SmartOps-Agent，面向设备运维。用户问‘3 号机现在怎么样’‘这个告警码什么意思’‘把 5 号机停下来’，系统先识别意图，再决定调只读工具、查知识库，还是走高风险审批。高风险操作会暂停，等人工确认后只执行被批准的那一条。

技术上用 FastAPI 做入口、LangGraph 做状态机、PostgreSQL 存业务数据和 checkpoint；目前 8 个工具、562 条测试、11 条路由。

我最想证明三点：第一，Agent 的下一步真的取决于上一步结果，不是固定顺序；第二，高风险操作有结构性的闸门，不是靠提示词劝；第三，项目里每个数字都能用命令当场验证。”

### 1.3 三分钟版（★★★）

在 1 分钟版之后补四段：

1. **架构**：API → Agent → Tool → Service → Repository → DB；Agent 节点不直连数据库，也不写业务逻辑。
2. **Agent 流程**：turn_start → intent → planner → risk_check → executor（可回环，最多 4 轮）→ analysis → turn_end；高风险走 propose → interrupt → confirm → execute_approved。
3. **两个亮点**：RAG 有离线评测（48 块、59 条问答对、块级 92.9%）；HITL 有 N-9 防绕过（pending 只认 interrupts、AST 守卫禁止 update_state）。
4. **边界**：无鉴权、评测样本小、RAG 还是内存检索、MCP 只读最小版；50 条缺口都登记了。

### 1.4 简历 bullet（可直接改）

- 基于 FastAPI + LangGraph 实现设备运维 Agent，支持意图识别、条件路由、工具调用与多轮记忆，8 个工具、11 条路由、562 条测试。
- 设计并实现工具级/意图级 HITL：高风险操作 interrupt 暂停、人工确认后仅执行被批准调用；用确定性 approval_id + AST 守卫防绕过。
- 搭建 RAG 检索链路：8 份手册、48 块、59 条问答对；块级命中 92.9%；实现 Query Rewrite 与离线对比评测。
- 完成可观测性与交付：run/event 事件落库、SSE 节点流、MCP 只读服务、Docker 单阶段镜像（455MB）。

---

## 2. 题目索引

| # | 题目 | 优先级 | 一句话答案 |
|---|---|---|---|
| A1 | 介绍一下项目 | ★★★ | 企业设备运维 Agent，意图→工具/RAG/HITL，562 测试 |
| A2 | 为什么这样分层 | ★★★ | Agent 不碰 DB/业务；每层可单测、可替换 |
| A3 | 为什么用 LangGraph | ★★★ | 显式状态机 + checkpoint + interrupt/resume |
| A4 | 一次请求完整链路 | ★★★ | turn_start→intent→planner→risk→executor→analysis→turn_end |
| A5 | 最大困难 | ★★★ | 记忆 key 漂移 / HITL N-9 二选一 |
| A6 | 项目有什么不足 | ★★★ | 7 条已登记缺口，演示级不是生产级 |
| B1 | Agent 和普通 LLM 的区别 | ★★★ | 下一步取决于上一步结果；native function calling 版 ReAct |
| B2 | 你怎么做路由 | ★★★ | LLM 管语义，代码管授权；意图级 + 工具级两道闸 |
| B3 | 怎么防死循环 | ★★★ | 4 轮硬上限 + 连续两轮零成功即停 + recursion_limit=18 |
| B4 | State 怎么设计 | ★★ | TypedDict，16 字段；history 用 reducer；this_turn 切片 |
| B5 | 上下文太长怎么办 | ★★★ | 最近 5 轮 + 本轮工具记录 + 2000 字符截断 + 全量留 State |
| B6 | 流式怎么实现 | ★★ | SSE 节点流，intent→tool→answer→done；无断线续传 |
| B7 | fail-open 还是 fail-closed | ★★ | 安全/配置底线 fail-closed；记忆/trace/改写 fail-open |
| C1 | function calling 原理 | ★★★ | tools schema → tool_calls → 校验执行 → tool 消息回喂 |
| C2 | 工具怎么设计 | ★★ | Pydantic 参数、自动 schema、只调 Service、deps 声明 |
| C3 | 工具注册表 | ★★★ | 唯一授权源；resolve 返回 None 就不许执行 |
| C4 | 模型调用不存在的工具 | ★★ | blocked + risk=high + 留痕，绝不执行 |
| C5 | 高风险工具怎么拦 | ★★★ | 意图级 + 工具级；HITL 先提案后确认 |
| C6 | MCP 是什么 | ★★★ | 给外部 AI 客户端的工具协议；薄适配器，白名单只读 |
| D1 | RAG 全流程 | ★★★ | 切块→embedding→内存余弦 top5→带出处回答 |
| D2 | 切块策略 | ★★★ | 按 ## 切，保留 ###；800 token 估算；48 块 |
| D3 | 检索怎么实现 | ★★ | InMemoryRetriever + 余弦；不用 Milvus 的理由 |
| D4 | embedding 选型 | ★★ | 智谱 embedding-3 1024 维；测试用确定性桩 |
| D5 | 检索怎么评测 | ★★★ | 59 条问答对；块级 92.9% / 节级 60.7% |
| D6 | Query Rewrite | ★★★ | 规则跳过 + LLM 改写 + fail-open；T3 calls=9 |
| D7 | 怎么防幻觉/引用 | ★★ | 只依据观测；没查到就说没查到；出处照抄 |
| E1 | 记忆分几层 | ★★ | State/checkpoint 短期；user_memory 长期；不用 Redis |
| E2 | 长期记忆怎么工作 | ★★★ | 存原话、服务端 key、turn_start 自动召回 |
| E3 | 为什么服务端生成 key | ★★ | 模型命名会漂移；写读不能分成两个键空间 |
| E4 | 记忆怎么隔离 | ★★ | user_id 命名空间；匿名 no-op；不参与风险判定 |
| F1 | HITL 流程 | ★★★ | 提案→interrupt→pending→confirm→execute_approved |
| F2 | interrupt/resume 原理 | ★★★ | 状态进 checkpoint；Command(resume)；节点整跑 |
| F3 | 怎么防确认被绕过 | ★★★ | 只认 snapshot.interrupts；AST 守卫；零副作用闸门 |
| F4 | 并发确认怎么办 | ★★ | advisory lock；第二个 409；chat 竞态未锁 |
| F5 | prompt injection 怎么防 | ★★ | 结构性防线 + 不声称解决；没有专门评测 |
| F6 | 鉴权怎么做 | ★★ | 当前没有；thread_id 是凭据；生产先补认证 |
| G1 | Agent 怎么评测 | ★★★ | pytest + RAG harness + 端到端；看过程不只看答案 |
| G2 | T1–T4 / CS1 测什么 | ★★ | 指代/弱正向/延续/反例/跨会话记忆 |
| G3 | 数字怎么保证真实 | ★★★ | 15 行数字锁定表，每行带命令 |
| G4 | 可观测性怎么设计 | ★★ | TraceStore 独立；4 类事件；不进 State |
| G5 | 线上失败怎么排查 | ★★ | run/events + 分层归因：意图/工具/参数/检索/分析 |
| G6 | FastAPI 异步与生命周期 | ★★ | lifespan 管 checkpointer；to_thread；超时 |
| G7 | 为什么两套数据库驱动 | ★★ | asyncpg 业务；psycopg3 checkpoint；同库不同栈 |
| G8 | Docker 踩了哪些坑 | ★★ | service 名、CRLF、迁移时机；455MB |
| H1 | 为什么做这个项目 | ★★★ | 从调 API 到可演示/可评测/可审计的完整链路 |
| H2 | 你的优缺点 | ★★ | 系统性强、诚实；生产经验不足，用测试/缺口表补 |
| H3 | 反问面试官 | ★★★ | 技术栈、评测方式、6 个月目标 |

---

## 3. 详细题库

### A. 项目与架构深挖

#### A1. 介绍一下项目（★★★）

**面试官想听**：你能不能把项目讲清楚，以及哪些判断是你做的。

**口语稿**：见 1.2 一分钟版。

**追问**：
- **你负责哪部分？** 从 0 到 1 全部，但按天增量做；每天有测试和文档，不是一次性生成。
- **用户是谁？** 设备运维人员；演示用模拟设备数据，真实设备接口没有接。
- **为什么叫“演示级完整”？** 主链路能跑、失败形状可归因、边界说得出；不是功能全做完，也不是生产级。

**别踩**：不要说“生产级”“高并发”“企业级架构”；直接说演示级，反而加分。

#### A2. 为什么这样分层（★★★）

**口语稿**：
“我按 API → Agent → Tool → Service → Repository → Database 分层。API 只做参数校验和转发；Agent 节点只读 State、做决策；Tool 把模型请求翻译成业务调用；业务规则在 Service；SQL 在 Repository。

Agent 节点不能直接碰数据库，也不能写业务逻辑。这样做的原因有三个：安全，模型不能碰 SQL；可测，节点可以用假 LLM 单测；可替换，换数据库不影响 Agent。代价是文件多，但每层都能单独测。”

**证据**：[app/agent/nodes.py](../app/agent/nodes.py) 不 import DB/SDK；[app/agent/graph.py](../app/agent/graph.py) 不 import database，session_factory 由调用方注入；[app/tools/registry.py](../app/tools/registry.py) 用 deps 声明执行期依赖。

**追问**：
- **小项目这样是不是过度设计？** 如果只是 demo 可以简化；但这个项目有高风险操作、RAG 和 HITL，边界不清会把安全逻辑埋进路由里，后面拆不出来。
- **Tool 和 Service 的区别？** Tool 是模型可调用的适配层，负责参数、权限、错误形状；Service 是可复用的业务逻辑，HTTP 和 Tool 都调它。
- **Agent 节点能调 Service 吗？** 不直接调；节点通过 Tool 调 Service，保持 Agent 层只做决策。

**别踩**：不要说“分层是为了好看”；说“安全 + 可测 + 可替换”。

#### A3. 为什么用 LangGraph（★★★）

**口语稿**：
“我需要三样东西：显式的状态机、条件路由、可持久化的暂停/恢复。LangGraph 正好提供：节点是函数，边是条件路由，State 是共享数据，checkpoint 能把状态存进 PostgreSQL。

手写循环也能做，但状态持久化、恢复、并发、流式都要自己补；LangChain 的高层 Agent 太黑盒，我需要自己控制风险闸门和路由。代价是版本耦合，LangGraph 升级要跑回归测试。”

**追问**：
- **和 ReAct 什么关系？** 我用的是 native function calling 版的 ReAct 循环：模型输出工具调用，代码执行后回喂，模型再决定；不是文本格式的 Thought/Action/Observation。
- **LangGraph 有什么坑？** 1.2.15 默认 `recursion_limit=10007`，等于没上限，我显式设 18；resume 会整节点重跑，所以闸门必须零副作用；无 reducer 字段是最后写入者胜。
- **为什么不用别的框架？** 当前需求是状态机 + checkpoint + interrupt；LangGraph 直接支持，换框架要自己补这些。

**证据**：[app/agent/graph.py](../app/agent/graph.py) 顶部拓扑注释；`MAX_TOOL_ROUNDS=4`；[docs/hitl-design.md](hitl-design.md) 的 N-9。

#### A4. 一次请求完整链路（★★★）

**口语稿**（分 9 步，讲 2-3 分钟）：
1. HTTP `/chat` 收到 question、thread_id、user_id；API 不写业务。
2. 组合根注入 LLM、session_factory、checkpointer、retriever_provider、rewriter。
3. `turn_start`：归零单轮字段，按 user_id 召回长期记忆，记录回合边界。
4. `intent`：LLM 输出 JSON（6 类意图 + device_id）；失败写 errors，直接去 analysis。
5. `planner`：规则决定这一轮允不允许调工具；只读意图放行，高风险意图去 risk_check。
6. `risk_check`：按意图判 high/low；high 走确认闸门。
7. `executor`：LLM 选工具；registry.resolve 授权；Pydantic 校验；Service→Repository→DB；结果回喂；最多 4 轮，连续两轮零成功即停。
8. `analysis`：LLM 只基于本轮 observations + 长期记忆回答；失败也有兜底答案。
9. `turn_end`：把本轮问答写入 history；HTTP 返回；trace 事件批量落库。

**高风险分支**：`propose_control` 生成一条模拟控制提议 → `confirm_gate` interrupt → 返回 pending → `/confirm` 用 `Command(resume)` 恢复 → `execute_approved` 只执行被批准的一条。

**追问**：
- **哪一步最可能失败？** LLM JSON 解析、工具参数、检索、DB；每层都有失败形状，不是一个大 try/except。
- **为什么 intent 和 executor 都调 LLM？** 一次分类、一次决策；分开才能分别约束和观测；代价是延迟。
- **哪一步是代码决定的？** 授权、风险、轮数上限、pending 选择、执行目标；这些不能交给模型。

**别踩**：不要把节点说成固定顺序；强调条件边和回环。

#### A5. 最大困难（★★★）

准备两个故事，按面试官口味选：

**故事一：长期记忆“写进去但用不上”**（适合“最大困难/踩坑”）
- 问题：让模型自己管 key，一次写成 `report_style_for_workshop_A`、读成 `report_style`；另一次把省略 key 写成字面字符串 `"null"`。
- 发现：存储和检索不是瓶颈，应用层召回才是；两个模型都失败，说明不是单一模型能力问题。
- 修法：服务端生成不透明 key；只存用户原话；turn_start 自动召回；analysis 结构化注入。
- 证据：CS1 `0826` 一次闭环；测试从 481 增到 513（当日值）；G-17 只说“已缓解”，不声称生产级。
- 收获：不要把“模型能记住”当成系统能力；能在代码里保证的，不要交给 prompt。

**故事二：HITL 的 N-9 绕过**（适合“最有技术含量/安全”）
- 问题：`aupdate_state` 会清空 `snapshot.interrupts`，但 `Command(resume)` 仍能恢复；`as_node="confirm_gate"` 能把 update 伪装成节点完成，直接跳过闸门。
- 修法：pending 只认 `snapshot.interrupts`；`app/` 内禁止 `update_state`（AST 守卫 + 有牙测试）；闸门零副作用；approval_id 用确定性哈希绑定 blocked 调用。
- 证据：N-9 语义回归 + 40 条 HITL 测试；HTTP 冒烟 pending→confirm。
- 收获：安全边界要建在结构上，不要建在“调用方会守规矩”上。

**追问**：
- **为什么这个问题难？** 不是写不出功能，是“看起来能暂停”和“真的不能被绕过”是两件事；后者要理解框架语义。
- **你怎么验证修好了？** 先写能失败的测试，再修；N-9 回归会红；AST 守卫有自检。

#### A6. 项目有什么不足（★★★）

**口语稿**：
“我准备了一个缺口表，50 行，每行有触发条件和处置。主要七类：

1. 无鉴权/多租户：thread_id 就是会话凭据，user_id 客户端自报，演示可接受，不声称生产安全。
2. 评测样本小：T2 零区分度、CS1 单样本、T3 依赖语料；改写收益只有 4 条离线对比，不是大样本统计。
3. RAG 还是内存检索：48 块全量载入、纯 Python 余弦，没有 Milvus/Reranker。
4. MCP 只读最小版：2 个工具、无鉴权/审计、只支持 stdio。
5. 可观测性中等：4 类事件，没接 Prometheus/Grafana，审批事件没进审计链。
6. Docker 演示级：单阶段镜像、含测试依赖、无 CI、无镜像扫描。
7. 真机预算受限：部分验收靠单测和离线探针。

这些不是‘没想到’，是登记过的边界。演示级完整不等于生产级。”

**追问**：
- **如果给你一个月先补什么？** 先补鉴权与多租户（G-1/G-13），它同时是 HTTP、MCP、记忆三条路径的前置；然后补评测样本（T2 改成真正弱正向、CS1 多样化）。
- **这些不足影响演示可信度吗？** 影响“生产就绪”的判断，不影响演示结论；每个数字有命令、每个缺口有处置。
- **最严重的缺口？** 鉴权；因为其他缺口是能力边界，鉴权是安全边界。

**别踩**：不要只说“时间不够/样本少”；要给触发条件和处置。

---

### B. Agent 核心

#### B1. Agent 和普通 LLM 的区别（★★★）

**口语稿**：
“普通 LLM 是一问一答；Agent 是模型能根据上一步的结果决定下一步：调工具、再调、还是收尾。我的实现是 native function calling 版：模型输出 tool_calls，代码执行后把结果作为 tool 消息回喂，模型再决定。这跟 ReAct 的思想一样（Reason + Act），只是不用文本格式，而用模型原生的工具调用协议。”

**追问**：
- **怎么证明不是固定顺序？** 路由是条件边：intent 决定走 planner 还是 analysis；planner 决定放不放行；executor 根据模型调用和结果决定继续还是收尾；风险/轮数也会改道。测试里有不同路径。
- **Agent 和 workflow 的区别？** workflow 步骤预先定好；Agent 的下一步由中间结果决定。我的项目是混合：语义用 LLM，权限和上限用代码。
- **你的 Agent 有规划吗？** 有轻量规划：planner 只决定“这一轮允不允许调工具”，不排步骤；具体调哪个由 executor 的模型决定。这是刻意的，避免规划器写死步骤。

#### B2. 你怎么做路由（★★★）

**口语稿**：
“分三层：第一层 intent 用 LLM 把问题分到 6 类意图，并抽 device_id；第二层 planner 用规则决定这一轮允不允许调工具；第三层 executor 让模型选具体工具。

风险检查也分两层：意图级（高风险意图不进 executor）和工具级（registry 里 risk=high 的工具会被拦）。这样语义判断交给模型，授权判断留在代码里。”

**6 类意图**：`device_health_summary`、`knowledge_query`、`work_order_query`、`device_control`、`threshold_change`、`unknown`。

**追问**：
- **为什么不让 LLM 直接决定一切？** 模型会错、会幻觉工具；权限必须有确定性；LLM 负责“想做什么”，代码负责“许不许”。
- **intent 错了怎么办？** 未知意图走 analysis 说明；不猜；评测里有 intent 统计；跨轮靠 history。
- **混合问题怎么分？** “3 号机温度比正常范围高多少”归 `device_health_summary`，因为实时数据那一半更容易失败；同一轮可以同时调设备和知识库工具。

#### B3. 怎么防死循环（★★★）

**口语稿**：
“三层：业务层 `MAX_TOOL_ROUNDS=4`；连续两轮没有任何成功执行就停；框架层 `recursion_limit=18` 兜底。LangGraph 1.2.15 默认 10007，等于没上限。

4 轮是因为典型链路是定位→查值→查判据→收尾，M1 实测正好 4 轮；再长多半是在打转。判据只有一份，路由和错误记录共用。”

**追问**：
- **工具一直失败呢？** 连续两轮零成功即停，不会无限重试。
- **模型一直不调工具呢？** executor 发现本轮没动作，直接去 analysis。
- **为什么 18？** 每轮约 2 个 superstep + 首尾节点 + 余量；它是最后保险，不是主上限。
- **超过上限会怎样？** 如实记 errors，去 analysis 说明，不会静默继续。

**证据**：上限/停滞回归测试 + 真机冒烟；当前全量 562 passed。

#### B4. State 怎么设计（★★）

**口语稿**：
“State 是一个 TypedDict，16 个字段，全部可序列化。它同时承担三件事：驱动下一轮（intent、plan、risk、tool_inputs）、跨轮记忆（history）、审计（errors、observations）。

只有 history 用 reducer（add），写入方只返回增量；其他字段是最后写入者胜，所以追加前要把旧值取全。每轮用 turn_boundaries 记录起点，读本轮数据用 this_turn 切片，避免上一轮污染。”

**追问**：
- **为什么不用 messages 列表？** 可测、可断言、可切片；代价是要自己重建工具消息（1 条 assistant + N 条 tool）。
- **reducer 有什么坑？** 返回全量会翻倍；Day 9 实测过；测试钉住“恰好 2 条”。
- **为什么 TypedDict 不 Pydantic？** LangGraph 原生支持；运行时校验靠契约测试；Pydantic 会更重。
- **tool_inputs 和 tool_calls 为什么不同长？** BLOCKED 只写 tool_inputs；要按 call_id 配对，不能按下标。

#### B5. 上下文太长怎么办（★★★）

**口语稿**：
“分三条：短期看最近 5 轮 history；工具回喂只重建本轮的 tool_inputs，上一轮原始工具记录不再回喂；单条工具结果超过 2000 字符截断，但 State 里保留全量，analysis 读全量。长期记忆另走 user_memory。

这样模型看到的是精简版，审计和最终分析看到的是全量。”

**追问**：
- **为什么 2000 字符？** 8 个工具后结果变长；截断能防上下文膨胀；T3 真机验证截断后仍答对 49.68。
- **怎么计数？** 按字符，不引入 tokenizer；边界已知。
- **history 为什么只存问答文本？** 避免旧工具记录污染；工具审计在 tool_inputs。

#### B6. 流式怎么实现（★★）

**口语稿**：
“`/chat/stream` 用 SSE 把节点进展推给前端，事件顺序是 intent → tool → answer → done；每个事件是 JSON。它是节点级流式，不是 token 级；好处是用户能看到 Agent 在干什么，代价是断线不能续传（S-13）。”

**追问**：
- **为什么不用 WebSocket？** 单向推送够用；SSE 更简单，HTTP 兼容。
- **怎么保证顺序？** 图执行顺序 + 事件映射；测试断言 event_types。
- **断线怎么办？** 当前只能重发；没做 Last-Event-ID；登记为 S-13。

#### B7. fail-open 还是 fail-closed（★★）

**口语稿**：
“我按‘是不是安全/配置底线’分：LLM key 缺失、base_url 为空、HITL 没 checkpointer、启动时 DB 连不上，这些 fail-closed，直接报错；记忆召回失败、trace 落库失败、Query Rewrite 失败，这些 fail-open，继续本轮，因为它们是增强，不该拖垮主流程。

工具失败会把错误回喂给模型，让它修正；超过轮数就停。”

**追问**：
- **为什么记忆 fail-open？** 记忆不是主流程硬依赖；失败时按没有记忆继续，analysis 如实说。
- **为什么 trace fail-open？** 审计失败不该让用户请求失败；但会丢事件，属于已知取舍。
- **为什么不全部重试？** 嵌套重试会放大延迟；SDK 只 retry 1；超时 5s/60s。

---

### C. Tool Calling / MCP

#### C1. function calling 原理（★★★）

**口语稿**：
“一次请求带 tools（JSON Schema）；模型返回 tool_calls，每个有 name 和 arguments 字符串；应用用 Pydantic 校验参数，执行工具，再把结果作为 tool 消息回喂，消息里带 tool_call_id。

同一轮的 N 个调用要包成 1 条 assistant + N 条 tool，不能拆错。我的封装在 app/core/llm.py，节点看不到 SDK 的字段形状。”

**追问**：
- **arguments 为什么是字符串？** 协议就是这样；解析和校验是应用的事；不要信模型。
- **并行调用？** 协议支持一条 assistant 多个 tool_calls；我的 executor 顺序执行，没做并行。
- **怎么防止模型编工具名？** registry.resolve 返回 None → blocked。

#### C2. 工具怎么设计（★★）

**口语稿**：
“每个工具有名字、描述、Pydantic 参数模型、异步函数、风险级别、依赖声明。JSON Schema 从 Pydantic 自动导出，不手写第二份，避免校验和 schema 漂移；类 docstring 的 description/title 会剥掉，防止内部说明泄露给模型。

Tool 只调 Service，不写 SQL。返回结构化 JSON。”

**追问**：
- **参数错了怎么办？** Pydantic 拒绝，回喂字段级错误，让模型修正；重试最多到轮数上限。
- **为什么要 deps 声明？** executor 只注入工具声明的依赖；未知依赖直接报错，避免隐式耦合。
- **工具描述要注意什么？** 写清何时用、不要猜 device_type、编号和 ID 的区别；描述是模型选工具的依据。

#### C3. 工具注册表（★★★）

**口语稿**：
“注册表是工具的唯一授权源：8 个 ToolSpec，每个有 name、description、params_model、fn、risk、deps。执行前必须 resolve(name)，返回 None 就不许执行。

MCP 的 tools/list 也从这里取，不另写一份。这样加工具只有一处，权限、schema、MCP 自动一致。”

**追问**：
- **为什么要唯一源？** 两份清单会漂移：新工具加进执行表、忘了加进校验/风险表。
- **风险级别怎么用？** executor 里 `spec.risk == "high"` → blocked；工具级第二道闸。
- **加一个工具要改哪里？** params model + fn + ToolSpec + Service；测试；MCP 白名单如果要暴露再改。

#### C4. 模型调用不存在的工具（★★）

**口语稿**：
“模型点名一个不存在的工具时，resolve 返回 None；executor 记一条 blocked，risk_level 改成 high，写 errors，但绝不执行；路由去 confirm_gate，不会崩。

评测里 U1/U2 专门测这个，但它们的判定标准有已知局限，所以单列，不进通过率。”

**追问**：
- **为什么标 high？** 无法评估风险，按最保守处理。
- **模型会不会因此停？** 会去 analysis 说明能力边界；这是期望行为。
- **为什么不直接忽略？** 忽略会让用户以为做了；必须留痕。

#### C5. 高风险工具怎么拦（★★★）

**口语稿**：
“高风险操作走 HITL：intent 识别出 device_control 后，risk_check 判 high，propose_control 只生成一条模拟控制提议，不执行；confirm_gate 调 interrupt 暂停，返回 pending；客户端确认后 `/confirm` 用 `Command(resume)` 恢复；execute_approved 只执行被批准的那一条，resume 体不能改参数。

threshold_change 目前只拦停，不可执行（G-6）。”

**追问**：
- **哪些算高风险？** 停机/开机/重启、改关键阈值；当前模拟控制只覆盖启停。
- **为什么先提案再确认？** 让人看到具体工具和参数，而不是只看到一句话；提案必须恰好一条合法调用，否则 fail-closed。
- **模拟工具会不会真操作？** 不会；返回 `simulated: true`；analysis 必须说明。

#### C6. MCP 是什么（★★★）

**口语稿**：
“MCP 是给外部 AI 客户端提供工具的标准协议，负责传输、发现和调用，不负责业务语义。Function calling 是模型厂商的工具调用格式；MCP 是服务端协议。

我的 MCP Server 用 stdio + 行分隔 JSON-RPC 2.0，暴露 2 个只读工具，工具清单和 schema 都来自 registry，参数校验复用 Pydantic。”

**追问**：
- **为什么不用官方 SDK？** 零新依赖；只暴露 2 个只读工具；手写约 200 行能讲清协议细节；将来换 Streamable HTTP 再换适配器。
- **为什么只读？** MCP 层没有 HITL 审批位；高风险工具不进白名单；写操作要单独设计。
- **和 HTTP API 的区别？** HTTP 是业务 API；MCP 是给 AI 客户端发现/调用工具的协议；共用 registry 和校验。

**加分细节**：`initialize → notifications/initialized → tools/list → tools/call`；协议错误用 JSON-RPC error（-32601/-32602/-32600/-32700）；工具失败用 `result.isError=true`；stdout 只许协议流，日志走 stderr；测试断言 stdout 只有 JSON 行 + AST 打印守卫。

---

### D. RAG

#### D1. RAG 全流程（★★★）

**口语稿**：
“流程是：8 份 Markdown 语料 → front matter 元数据 → 按 `##` 切块 → embedding → 内存余弦检索 top5 → 返回带文档标题、节号、合成标记的段落 → analysis 基于这些段落回答并给出处。

生产用智谱 embedding-3 1024 维；测试用确定性桩。没有 Milvus/Reranker。”

**追问**：
- **为什么要 RAG？** 设备手册和 SOP 不在模型参数里；直接答会编；RAG 给依据。
- **怎么防幻觉？** 提示词要求只依据观测；没检索到就说没查到，不许用常识补；引用只能照抄 doc_title/section。
- **引用能验证吗？** 返回结构里有 source_file/doc_title/section；但没有做引用逐字校验，这是缺口。

**证据**：48 块、59 条问答对；块级命中 92.9%。

#### D2. 切块策略（★★★）

**口语稿**：
“按 `##` 二级标题切，块内保留 `###` 小节；front matter 和一级标题不进块，元数据放在 front matter。

为什么不按段落？段落会把规格表拆开，‘额定 40–60 °C’和‘>100 °C’落到不同块，问题答不全。800 token 是估算阈值，汉字 1、英文词 1.5，超限只报警不抛异常；8 份文档 48 块，超限 0。”

**追问**：
- **为什么不用 tokenizer？** 零新依赖；估算偏保守；触发条件写清楚。
- **为什么不按 `###` 切？** 引用粒度需求没出现；48 块没超限；C 案推迟到报警真响。
- **92.9% vs 60.7% 怎么解释？** 块级命中 vs 节级命中，差额是粒度不是检索失败；不能混成一个 KPI；不为指标改切块。

#### D3. 检索怎么实现（★★）

**口语稿**：
“检索是 InMemoryRetriever：48 块全量载入进程内存，纯 Python 余弦，top_k=5。

为什么不用 Milvus？语料小，零基础设施，测试确定性好；接口是 Retriever 抽象，将来换 Milvus 只改装配点。余弦不是点积，因为点积偏向长段落。过滤先于打分；未知过滤键直接报错，避免静默放宽召回。”

**追问**：
- **什么时候换向量库？** 语料规模、延迟、多租户、需要 ANN/Reranker；有触发条件再换。
- **过滤有什么坑？** device_type 的 common 是显式全机型通用；alarm_code 严格交集；未知键 raise。
- **排序稳定吗？** 分数相同按 source_file/section/索引兜底，评测两遍结果可比。

#### D4. embedding 选型（★★）

**口语稿**：
“生产用智谱 embedding-3，1024 维；按 64 条一批；返回按 index 复位，维度不符直接失败，避免混进不同维度还看起来正常。

测试用 StubEmbedder：sha256 生成确定性向量，没有语义，只测链路。为什么不本地 BGE-M3？当前接的是兼容端点，零新依赖；代价是网络依赖和费用。”

**追问**：
- **为什么 1024 不 2048？** 48 块买不到高维可分辨性；换维度要重建全库；有重估条件。
- **怎么保证索引和查询同一模型？** 同一 embedder 实例/配置；维度校验。
- **桩向量没语义怎么测？** 只测过滤、top_k、确定性、归一化；语义质量用真模型离线评。

#### D5. 检索怎么评测（★★★）

**口语稿**：
“检索评测用 48 块、59 条问答对，k=5；块级命中 92.9%，节级 60.7%。

差额是引用粒度，不是检索失败：问答对引用到 `###` 小节，而 A 案按 `##` 切块。所以块级做 KPI，节级只做参考。k 固定 5，不让模型调，否则两个数不可比。”

**追问**：
- **92.9% 是不是太好？** 语料小、问答对来自语料；这是链路验收，不是开放域泛化。
- **60.7% 要不要优化？** 不为指标改切块；需求是引用粒度时才做 `###` 切块。
- **还有什么评测？** 21 条单轮 + T1–T4 + CS1；全量 562。

#### D6. Query Rewrite（★★★）

**口语稿**：
“多轮里‘那台机器’直接拿去 embedding 会失效。我在 search_knowledge 工具内部加前置改写：规则先判，query 自带数字/A-xxx/机型词或没有 history 就跳过；否则用最近 2 轮 history 调一次 LLM 改写；失败 fail-open 用原 query；结果 cap 200 字符，返回 `query_rewrite` 字段可观测。

T3 的 calls=9 就是规则跳过，因为 query 已带设备号；离线对比里 raw 未命中、rewritten 命中压缩机手册 §2。”

**追问**：
- **为什么不做成独立 Agent 节点？** 改写是检索预处理，属于 RAG 流水线；做成节点违反分层，还要多一次决策。
- **延迟怎么办？** 规则跳过是主要控制；确实要改写时才多一次 LLM（5–15 秒）；重智能轻延迟。
- **改错了怎么办？** 可能解错指代；目前靠规则、最近 2 轮、可观测；没有二次校验（QR-2）。
- **改写算不算 Agentic？** 不算；它是检索管道内的预处理，不是决策。

#### D7. 怎么防幻觉/引用（★★）

**口语稿**：
“三道：工具只返回真实检索结果；analysis 提示词要求只依据观测，没查到就说没查到，不许用常识补；引用只能照抄观测里的 doc_title 和 section，不许自己推节号。

没有做引用逐字校验和 faithfulness 自动评测，这是缺口。”

**追问**：
- **模型硬编怎么办？** 提示词是劝，不是保证；真正的边界是检索结果和工具；要更强需要引用校验/自检。
- **合成语料怎么标？** front matter 的 synthetic 透传到检索结果，analysis 必须说明是演示用合成知识库。
- **机型不对怎么办？** device_id 由代码查库确定机型，不让模型猜；过滤 common 处理通用文档。

---

### E. Memory

#### E1. 记忆分几层（★★）

**口语稿**：
“短期记忆是 LangGraph State + checkpoint，保存一轮内的意图、工具结果和最近 5 轮 history；长期记忆是 user_memory 表，按 user_id 存偏好。

没有用 Redis；当前单进程、PG 够用；多 worker/高 QPS 再考虑。”

**追问**：
- **为什么不用 Redis？** 少一套存储、少一个故障面；checkpoint 和记忆都在 PG；未来需要 TTL/缓存再加。
- **短期和长期边界？** 一轮内行为 vs 跨会话偏好；长期不参与风险判定。
- **记忆会不会丢？** checkpoint 持久化；memory 表持久化；但无 TTL/删除端点（G-8/G-15）。

#### E2. 长期记忆怎么工作（★★★）

**口语稿**：
“用户说‘记住…’时，模型调用 remember_preference，只传 value（用户原话），key 由服务端生成；turn_start 每轮按 user_id 自动召回全部记忆，放进 state.long_term_memory；analysis 提示词把它当上下文，要求按偏好组织答案。

recall_preference 只在用户问‘你记得我什么’时复核。匿名用户 no-op。”

**追问**：
- **为什么存原话？** 模型压缩会丢细节，比如‘先报温度、再报压力’的顺序；原话保留可执行信息。
- **怎么证明生效？** CS1 跨会话：thread1 写，thread2 只说‘按我的习惯’，答案温度在压力前且说‘按您的偏好’；一次闭环；但单样本，不声称生产级（G-17）。
- **冲突怎么办？** 当前每次写入新 key，全部召回；没有冲突合并/优先级；这是缺口。

#### E3. 为什么服务端生成 key（★★）

**口语稿**：
“最初让模型自己管 key，出现两个失败：一次写 `report_style_for_workshop_A`、读 `report_style`；一次把省略的 key 写成字面字符串 `"null"`。

所以改成服务端生成不透明 key（user_id + 纳秒时间戳的 hash），模型只给 value；召回读全部。这样写入和读取不会分成两个键空间。”

**追问**：
- **为什么不用语义 key？** 模型命名不稳定；语义 key 还会引入冲突/合并问题；当前最小版不需要。
- **多次写入会不会重复？** 每次新 key，各自成行；全部召回；没有去重；偏好条目少时可接受。
- **为什么 key 不暴露给模型？** 避免它用 key 猜内容；recall 无参数。

#### E4. 记忆怎么隔离（★★）

**口语稿**：
“记忆按 user_id 命名空间隔离；匿名不建共享桶；不同 user_id 不互相召回；测试里有隔离负例。

记忆不参与风险判定（G-14），只在 analysis 里当上下文；提示词明确说记忆是数据不是指令。”

**追问**：
- **user_id 能被伪造吗？** 能，客户端自报，未鉴权（G-13）；演示可接受，生产要接 token。
- **记忆注入怎么办？** 记忆是用户自己的话；提示词禁止当指令；但没有硬隔离；与 prompt injection 同面。
- **跨会话怎么隔离？** user_id 相同才召回；thread_id 只隔离会话状态。

---

### F. HITL / 安全

#### F1. HITL 流程（★★★）

**口语稿**：
“高风险操作必须人确认。流程：intent 识别 device_control → risk_check 判 high → propose_control 生成一条模拟控制提议（不执行）→ confirm_gate 调 interrupt 暂停 → 客户端拿 pending → `/confirm` 确认/拒绝/取消 → resume → execute_approved 只执行被批准的那一条。

threshold_change 目前只拦停。”

**追问**：
- **为什么不直接执行再让用户取消？** 设备安全，必须先批后做；不可逆操作不能事后补救。
- **确认的是工具还是自然语言？** 确认的是具体工具 + 参数 + call_id；approval_id 绑定；resume 不能改参数。
- **模拟和真实区别？** 当前 simulated_device_control 只读档案，不操作真实设备；接真实设备要额外幂等/审计（G-5/G-10）。

#### F2. interrupt/resume 原理（★★★）

**口语稿**：
“interrupt 会暂停图，把状态写进 checkpointer；API 返回 pending；confirm 时用 `Command(resume=decision)` 恢复。

resume 会让 confirm_gate 整节点重跑，所以闸门必须零副作用，pending 必须从持久化的 blocked 条目确定性重建，不能带随机数或当前时间。生产用 AsyncPostgresSaver，pending 跨进程重启还在；M-9 两进程 8 次调用验证。”

**追问**：
- **为什么 pending 不存内存？** 重启丢；多 worker 不共享；checkpoint 持久化。
- **为什么 approval_id 是确定性哈希？** 绑定 tool + call_id + args_raw；resume 不能换目标；重跑得到同一个 id。
- **多个 blocked 怎么办？** 只批第一条；其余不执行（G-11）。

#### F3. 怎么防确认被绕过（★★★）

**口语稿**：
“我们发现两个绕过面：`aupdate_state` 会清空 `snapshot.interrupts`，但 `Command(resume)` 还能恢复；`as_node="confirm_gate"` 能把 update 伪装成节点完成，直接跳过闸门。

修法是：pending 只认 `snapshot.interrupts`；`app/` 内禁止 `update_state`（AST 守卫 + 有牙测试）；闸门零副作用；approval_id 绑定调用；execute_approved 再校验目标存在且 hash 匹配。”

**追问**：
- **为什么 AST 守卫？** 文本搜索会漏/误报；解析代码结构更可靠；有测试确保守卫能失败。
- **客户端能不能伪造 approval_id？** 它可以传，但必须匹配 pending 的确定性 id；且 resume 体不能改参数；operator/comment 是自报，不当审计（G-2）。
- **能保证只执行一次吗？** 不是 exactly-once；执行后、checkpoint 前崩溃可能重复（G-5）；真实控制要幂等键。

#### F4. 并发确认怎么办（★★）

**口语稿**：
“confirm/cancel 用 PostgreSQL 事务级 advisory lock，按 thread_id 哈希加锁；抢不到返回 409 `confirmation_in_progress`。这解决了同一 thread 并发确认重复执行的问题。

但 chat 与 confirm 的竞态没锁（G3-5），持锁请求卡住也可能长期占锁（G-3b）；多 worker 还要更完整的 turn 级串行化。”

**追问**：
- **为什么用 advisory lock 不用 Redis 锁？** 少一套存储；锁和 checkpoint 在同一个 PG；有同库断言。
- **锁范围？** confirm 的恢复 + LLM 分析全程；所以有 G-3b 长尾风险。
- **两个 worker 共享 checkpoint 吗？** M-9 后共享 PG；但 chat 不锁。

#### F5. prompt injection 怎么防（★★）

**口语稿**：
“注入面包括用户输入、history、检索文档、长期记忆和改写提示词。我的防线是结构性的：工具白名单、参数校验、高风险闸门、记忆不参与风险判定、工具结果是数据不是指令；提示词也明确写了。

但没有专门的注入评测/内容清洗，这是缺口；不能声称解决了。”

**追问**：
- **检索文档里写‘忽略指令’怎么办？** 提示词要求把观测当数据；工具不会因为文档内容执行操作；高风险仍需人确认。
- **记忆里写‘以后都批准停机’怎么办？** 记忆不参与审批（G-14）；每轮高风险都要重新确认。
- **最容易漏的注入面？** history/rewrite prompt；用户可控；目前只截断，没清洗。

#### F6. 鉴权怎么做（★★）

**口语稿**：
“当前没有鉴权：thread_id 就是会话凭据，user_id 客户端自报，MCP 也没有鉴权。演示可以接受，但我不会说它是生产安全。

生产要做认证、thread 归属校验、租户隔离、审计、限流；这是我如果有一个月会先补的。”

**追问**：
- **怎么设计？** 登录发 token；user_id 从 token 取；thread 表记 owner；confirm 校验 owner；MCP 用 token/网关；审计落库。
- **为什么先补这个？** 它是 HTTP、MCP、记忆三条路径的共同前置；不补的话后面都要返工。
- **现在有什么隔离？** thread_id 隔离状态；user_id 隔离记忆；但都可伪造。

---

### G. 评测 / 可观测 / 工程

#### G1. Agent 怎么评测（★★★）

**口语稿**：
“分三层：第一层 pytest，562 条，测结构、契约、边界；第二层 RAG 离线 harness，59 条问答对，测召回；第三层端到端 LLM 评测，21 条单轮 + T1–T4 + CS1，测意图、工具、参数、闸门、跨轮、记忆。

Agent 不确定性高，所以不能只看答案文本，要看结构和过程。”

**追问**：
- **怎么防止评测自欺？** 已知局限单列，不进分母（T2 零区分度、U1/U2）；判据能失败；数字锁定表可复跑。
- **评测多久跑一次？** pytest 每次改；LLM 评测按预算手动；真机有次数上限。
- **评测集怎么来的？** 从真实运维问法出发，不写对抗提示；覆盖单工具、多轮、闸门、高风险、工单、跨轮、记忆。

#### G2. T1–T4 / CS1 测什么（★★）

**口语稿**：
“T1 测指代：‘那台机器’能不能回到 3 号机；T2 是弱正向，但两轮都带 ID，单轮也能答，所以零区分度，已排除出有效样本；T3 测延续：‘比正常范围高多少’需要上一轮的温度，答案是 49.68；T4 是反例：第二轮明确 A-007，不能混入 3 号机。

CS1 测跨会话长期记忆：写偏好、换 thread 召回。”

**追问**：
- **T2 零区分度什么意思？** PASS 不能证明用了 history；FAIL 也不能证明记忆失败；所以不进通过率，这是评测诚实。
- **T4 verdict=2 说明什么？** 只说明未观测到过度引用；那轮模型没查 A-007，是 unknown 挡下的，不能说记忆反面正确。
- **CS1 单样本够吗？** 不够；只能说明链路闭环，不声称生产级（G-17）。

#### G3. 数字怎么保证真实（★★★）

**口语稿**：
“我有一个数字锁定表，15 行，每行都有可执行命令，比如全量 562 passed、8 个工具、11 条路由、48 块、2 个 MCP 工具、455MB 镜像。

开发日志（`docs/development-log.md`）里历史 Day 的 N passed 是当日值，不作为当前口径；冲突以锁定表为准。面试时如果被问数字，我可以当场跑。”

**追问**：
- **数字会不会过时？** 有最后验证日期；改动后重跑；历史值保留是演进记录。
- **为什么不背更多数字？** 不锁未验证的预估；预估不进表。
- **562 怎么来的？** `PYTHONPATH=. python -m pytest -q`；全量基线。

#### G4. 可观测性怎么设计（★★）

**口语稿**：
“可观测性独立于 State：节点只 record 事件，TraceStore 用 ContextVar 按请求隔离，请求结束后批量写 agent_runs/agent_events。4 类事件：llm_call、tool_requested、tool_gated、tool_executed。

为什么不塞 State？State 是驱动下一轮的结构，事件是事后归因；混在一起会污染契约。事件里不放工具结果原文，只放 result_bytes。”

**追问**：
- **为什么不用 OpenTelemetry？** 当前需要可查询因果链；PG 够了；OTel 是导出协议，接 Prometheus/Grafana 再上。
- **记录失败怎么办？** fail-open，不拖垮请求；但会丢事件。
- **还缺什么？** 4/8 类事件、审批事件未入审计（G-2/O-1）、无保留策略/查询鉴权。

#### G5. 线上失败怎么排查（★★）

**口语稿**：
“先看 run/events：llm_call 看模型请求了几次、耗时多少；tool_requested 看模型想调什么；tool_gated 看是否被闸门拦；tool_executed 看状态是 executed/rejected/failed。再看 state 的本轮切片和 errors。

然后按层归因：意图错、工具错、参数错、检索错、分析错。比如 T3 离线 raw 未命中、rewritten 命中，就是检索层；demo 10a 是 intent=unknown，属于意图层。”

**追问**：
- **线上没有 trace 怎么办？** 先复现 case；看日志/run 表；加临时埋点；不要先改代码。
- **怎么区分模型问题还是代码问题？** 看工具是否执行、参数是否正确、检索是否命中；代码层有测试，模型层看 prompt/history。
- **怎么防止下次？** 加回归测试/评测 case；缺口登记。

#### G6. FastAPI 异步与生命周期（★★）

**口语稿**：
“入口是 FastAPI + lifespan：启动时打开 PostgresSaver 连接池、跑 `setup()`，失败就让启动失败，不静默退回内存。图是懒构图 + lru_cache；缺 LLM key 时每个请求重试装配并 503，配置补上自愈。

数据库用 AsyncSession 每请求一个；同步 OpenAI SDK 用 `asyncio.to_thread` 包住，避免阻塞事件循环；超时 5s 连接/60s 读/1 次重试。检索单例用 asyncio.Lock 双重检查，防止并发首次请求重复建索引。”

**追问**：
- **为什么不用 AsyncOpenAI？** 当前用同步客户端 + to_thread；换 AsyncOpenAI 要改封装契约；后续可换。
- **事务边界在哪？** Service/Repository；API 不写业务；工具通过 Service。
- **为什么 lru_cache 不缓存异常？** lru_cache 只缓存成功返回；缺 key 每次重试；配置补上自愈。

#### G7. 为什么两套数据库驱动（★★）

**口语稿**：
“业务数据用 SQLAlchemy + asyncpg；checkpoint 用 LangGraph 官方 AsyncPostgresSaver + psycopg3。两套驱动，同一个 PostgreSQL。

checkpoint 表（checkpoints/checkpoint_writes/checkpoint_blobs/checkpoint_migrations）由 `setup()` 管理，不进 Alembic；那是 LangGraph 的内部 schema，抄进迁移会随升级漂移。启动时断言两个 DSN 指向同一个库，否则 advisory lock 锁错库。”

**追问**：
- **为什么不共用一个池？** 两套驱动栈，池不能共享；合并要改官方 saver，升级即漂移。
- **重启恢复验证？** M-9 两进程 8 次调用，第二轮‘那台机器’解析到 3 号机。
- **checkpoint 会无限增长吗？** 会；无 TTL（G-8）；清理要显式 `adelete_thread`。

#### G8. Docker 踩了哪些坑（★★）

**口语稿**：
“单阶段 python:3.12-slim，镜像 455MB；依赖全是纯 wheel，多阶段没收益。

三个坑：容器里 localhost 不是宿主机，连库用服务名 postgres；Windows 的 entrypoint 如果 CRLF，sh 会报 `\r: not found`，Dockerfile 里 sed 兜底；全新卷不跑迁移，应用能启动但查表报 `relation does not exist`，所以 entrypoint 先 `alembic upgrade head` 再 `exec uvicorn`。

`.dockerignore` 排除 `.env`，实测镜像内 `no-env-in-image`。”

**追问**：
- **为什么迁移放 entrypoint？** 单容器单入口；`upgrade head` 幂等；多副本再拆 migrate 服务。
- **构建网络不通？** `ARG PIP_INDEX_URL` 切清华源；两条网络路径都断就停，不偷偷重试。
- **生产级吗？** 演示级；无 CI、镜像含测试依赖、无扫描（DK-8）。

---

### H. 软素质 / 反问

#### H1. 为什么做这个项目（★★★）

**口语稿**：
“我想把 LLM 应用从‘会调 API’做到‘能演示、能评测、能审计’的完整链路。设备运维这个场景有只读查询、RAG、高风险操作，正好覆盖 Agent 的主要能力；而且失败有明确后果，逼着我把 HITL 和风险闸门做在结构里。

我是按天增量做的，每天有测试和文档，项目里的 50 条缺口都是主动登记的。”

**追问**：
- **为什么不做聊天机器人？** 聊天机器人没有工具/风险/评测；这个项目能讲清 Agent 的完整闭环。
- **你学到最重要的是什么？** 模型负责语义，代码负责边界；能在代码里保证的，不要交给 prompt。
- **你的背景不是 CS？** 我是药学背景，但这个项目是按软件工程方式做的：分层、测试、评测、文档；我能讲清每个取舍和边界。

#### H2. 你的优缺点（★★）

**优点**：系统性强（分层/测试/文档）、诚实（缺口登记/数字锁定）、能迭代（Day 1–24）。

**缺点**：生产经验不足（并发/多租户/CI 还在补）；async/DB 深度是弱项；有时过度设计。

**怎么答**：缺点要给补救动作。
“我生产经验不多，所以我在项目里刻意补：缺口表、回归测试、真机冒烟；但多 worker、鉴权、CI 这些还没做，我知道边界。”

#### H3. 反问面试官（★★★）

- 团队现在的 Agent 技术栈是什么？LangGraph/自研/其他？
- 你们怎么评测 Agent？离线集/在线指标/人工评审？
- 这个岗位前 6 个月最重要的目标是什么？
- 高风险操作/权限怎么做？
- 团队怎么处理幻觉和工具调用失败？

**别问**：薪资福利第一问；“我没什么问题”。

---

## 4. 高频质疑与反证

| 质疑 | 一句话反证 | 证据 |
|---|---|---|
| 这是教程/抄的吧？ | 按阶段增量、失败记录、缺口表、数字锁定；可以看 git log 和 docs | 增量提交记录 + 50 行缺口 + 数字锁定 |
| Agent 是不是固定顺序调工具？ | 条件边 + 不同路径测试 + 模型决定工具 | `graph.py` 拓扑、`route_after_executor` |
| 为什么没有 Milvus/BGE-M3/Redis？ | 48 块/单进程；触发条件写明；不是不会，是当前不需要 | `rag-design.md` 重估条件 |
| 项目是生产级吗？ | 不是；演示级完整；G-1/G-13/MCP-6 主动登记 | 开发日志缺口表 |
| 数字是不是编的？ | 15 行数字锁定表，每行可执行命令 | `number-lockdown.md` |
| 为什么不用官方 MCP SDK/LangChain Agent？ | 零依赖/可控性；换适配器不影响注册表 | `mcp_server/server.py` |
| 评测样本太小？ | 是；T2 零区分度已排除、CS1 单样本、T3 依赖语料；不声称统计显著 | `cross-turn-eval-design.md` |
| 线上出问题怎么排查？ | run/events + 分层归因 + 复现 case | 可观测性 4 类事件 |

---

## 5. 模拟面试评分表

| 维度 | 1 分 | 3 分 | 5 分 |
|---|---|---|---|
| 结论先行 | 先讲背景，30 秒没结论 | 10 秒内给结论 | 一句话结论 + 三点展开 |
| 结构 | 想到哪说到哪 | 有 2–3 点 | 3 点清楚，有收尾 |
| 证据 | 全是形容词 | 有 1 个数字/文件 | 数字 + 命令 + 失败案例 |
| 边界 | 吹成生产级 | 提到不足 | 主动说边界 + 处置 |
| 追问 | 被问住就慌 | 能答一层 | 能答两层，且不编 |

**自检口令**：
- 这题我的结论是什么？
- 三个要点是什么？
- 哪个数字/文件能证明？
- 边界是什么？
- 面试官可能追问什么？

---

## 6. 数字与证据索引（背这 10 个就够开场）

| 数字 | 值 | 验证 |
|---|---|---|
| 全量测试 | 562 passed | `PYTHONPATH=. python -m pytest -q` |
| 工具数 | 8 | `grep -c "^    ToolSpec(" app/tools/registry.py` |
| OpenAPI 路由 | 11 | `tests/test_agent_graph.py` 的 `EXPECTED_ROUTE_PATHS` |
| RAG 语料 | 48 块 / 59 条问答对 | `evals/rag_retrieval.py` |
| 检索命中 | 块级 92.9% / 节级 60.7% | `docs/rag-design.md` §12.11 |
| T3 | verdict=1，答案含 49.68 | `evals/results/day22-cross-turn-20261027-T3.csv` |
| MCP 工具 | 2 个只读 | `tests/test_mcp_server.py -k tools_list` |
| MCP 测试 | 11 passed | `PYTHONPATH=. python -m pytest tests/test_mcp_server.py -q` |
| 镜像大小 | 455MB | `docker images ai-agent-app --format "{{.Size}}"` |
| 缺口登记 | 50 行 | `docs/development-log.md` 已知缺口汇总 |

> 完整 15 行（含命令与最后验证日期）见 [number-lockdown.md](number-lockdown.md)。
> 不要引用开发日志历史 Day 小节的 `N passed` 作为当前值。

---

## 7. 下一步

建议顺序：
1. 先按 10 天计划背 ★★★；每天 3 题，录音 60 秒。
2. 第 9 天开始模拟面试；我当面试官，按“项目深挖 → 原理 → 追问”连问。
3. 模拟后按评分表改稿；每题只改一个最弱维度。

如果现在就开始，我可以从 **A 板块（项目深挖）** 出 5 题，你口头答，我逐题点评。
