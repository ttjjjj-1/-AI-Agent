# RAG 设计（Day 12 Step 0）

**状态：设计 + 1 份合成知识源样例（零代码、零依赖），2026-10-16。** 本文是 Phase 5 的第一份文档，只回答三件事：知识源从哪来、按什么规则造、将来怎么接。**不选向量库、不选 embedding**（§9 单列，留 Step 0 第二批）。

范围约束：不动 `app/` / `tests/` / `evals/` / `README.md`，不装任何依赖，不新建任何 `.py`。本步产物 = 本文 + `data/knowledge/A系列压缩机维修手册.md`（1 份样例）+ `data/knowledge/qa-pairs.yaml`（29 条）。另有两处范围外修正（`.gitignore` 的语料白名单两行、补真实的 `data/.gitkeep`），是发起裁定 A 之后执行的，见 §9 第 8 项。

配套文档：[cross-turn-eval-design.md](cross-turn-eval-design.md) §8.1（T3 → RAG 验收目标，本批知识源就是为它造的）、[http-endpoint-design.md](http-endpoint-design.md) §4（组合根装配先例，§6 沿用）、[memory-design.md](memory-design.md)（字段级划分与单列纪律）、AGENTS.md §8（五类知识源与 RAG 六段）。本文的"现状"事实全部来自 2026-10-16 的只读枚举与只读查询开发库 `smartops`。

---

## 0. 为什么先造数据，而不是先选向量库

一句话：**检索质量的上界由语料决定，选型只决定能不能逼近那个上界。** 项目今天没有任何一份知识源（§1），先选型等于对着空库调参——得出的结论没有可复现的判据。反过来，先有 1 份与真实数据对齐的样例 + 29 条可验证问答，就有了"检索是否命中"的判定基准，第二批选型时才有东西可比。

这也是 Day 10 的教训反过来用：那次是"先把能失败的判据造出来，再谈实现"；这次是"先把能被判定的语料造出来，再谈选型"。

---

## 1. RAG 代码现状枚举（只读，2026-10-16）

| 项 | 现状 | 证据 |
|---|---|---|
| `app/rag/` | **存在但为空目录**，连 `__init__.py` 都没有（Phase 1 骨架遗留） | `ls -A app/rag` 无输出 |
| 同类空占位 | `app/memory/`、`app/observability/` 同样为空 | 同上 |
| 代码引用 | 全仓（排除 docs / README / AGENTS）**真实命中 0 处** | `grep -rn "rag\|RAG"` 唯一命中是 [tests/test_tool_calling.py:240](../tests/test_tool_calling.py) 的 `# pragma: no cover`——"p**rag**ma" 里的三个字母 |
| 依赖 | `requirements.txt` 共 17 行 / **14 个包**（11 运行时 + 3 测试），**无** pymilvus / sentence-transformers / torch / numpy / langchain-* | [requirements.txt:1-17](../requirements.txt) |
| Docker | `docker-compose.yml` **只有 `postgres:16-alpine` 一个服务**，无 Milvus、无 Redis、无 etcd/minio（Milvus standalone 的两个必需依赖） | [docker-compose.yml:1-23](../docker-compose.yml) |
| `data/` | 存在且为空（本步起有内容） | `find data` 只返回自身 |
| Agent 工具 | 3 个只读设备工具：`get_device_health_summary` / `get_device_by_code` / `get_device_profile`；注册表是授权唯一来源 | [app/tools/registry.py:56-85](../app/tools/registry.py) |
| 意图分类 | 4 类：`device_health_summary` / `device_control` / `threshold_change` / `unknown`，**没有"查知识"这一类** | [app/agent/prompts.py:35-43](../app/agent/prompts.py) |
| 图拓扑 | 8 节点：`turn_start → intent →(条件) planner → risk_check → confirm_gate → executor → analysis → turn_end` | [app/agent/graph.py:72-109](../app/agent/graph.py) |
| 组合根 | `app/api/deps.py` 已是唯一装配点（`MemorySaver` 单例 + `lru_cache` 懒构图） | [http-endpoint-design.md](http-endpoint-design.md) §4 |

**结论**：RAG 是真正的零起点——没有半成品要拆，也没有既成事实要绕。唯二"已存在"的是两个空目录（`app/rag/`、`data/`）；本步只填 `data/`，`app/rag/` 仍留空（零代码）。

---

## 2. 数据库侧的硬事实（造数据的对齐基准）

来自只读查询开发库 `smartops` + 只读 `scripts/init_data.py`，2026-10-16：

| 事实 | 值 | 来源 |
|---|---|---|
| 设备数 / 编号 | 30 台，`A-001`～`A-030`（确定性生成） | [init_data.py:41-42, 74](../scripts/init_data.py) |
| 设备类型分布 | compressor 9 / motor 9 / valve 6 / pump 4 / sensor 2；**类型由 `random.choice` 随机分配** | [init_data.py:30, 79](../scripts/init_data.py) + 只读查询 |
| 状态分布 | normal 16 / warning 11 / fault 3 | 只读查询 |
| **A-003（"3 号机"）** | `compressor_003`，类型 **compressor**，位置 动力站，状态 **fault** | 只读查询（`id=3`） |
| A-003 最新历史 | 2026-10-07 09:15:25Z：**温度 109.68 °C / 压力 2.47 MPa / 振动 0.516 mm/s**，行状态 fault | 只读查询 |
| A-003 告警 | 6 条：ALM-T001 `critical` ×3（message = "repeated high temperature alarm"，**均未恢复**）+ ALM-T001 `high` ×1 + ALM-P001 `high` ×2 | 只读查询 |
| A-003 工单 | 1 张：`紧急维修 compressor_003`，`pending`，priority=**critical** | 只读查询 |
| 温度生成规则 | base 按状态（normal 45 / warning 65 / **fault 85**）+ trend（fault 设备第 100 点起每点 +0.5，末点 ≈ 85+24.5）+ 噪声 ±2 | [init_data.py:118-138](../scripts/init_data.py) |
| 压力 / 振动 | 2.5 ± 0.3 MPa；0.5 ± 0.1 mm/s——**全库没有任何一行超出这两个区间** | [init_data.py:125-126, 139-140](../scripts/init_data.py) |
| 行状态判据 | 温度 **> 80 → fault**；**> 60 → warning**；否则 normal | [init_data.py:143-146](../scripts/init_data.py) |
| 告警码取值 | 恰 4 个：ALM-T001 / ALM-P001 / ALM-P002 / ALM-V001 | [init_data.py:33-38](../scripts/init_data.py) |
| 告警码怎么来的 | warning/fault 设备随机 2–5 条，**码由 `random.choice` 随机挑**；fault 设备额外固定追加 3 条 ALM-T001 `critical`、发生在 12 小时内、均未恢复 | [init_data.py:171-204](../scripts/init_data.py) |
| 枚举词表 | `AlarmSeverity` = low/medium/high/critical；`DeviceStatus` = normal/warning/fault；`Priority` = low/medium/high/critical | [app/core/enums.py:10-33](../app/core/enums.py) |

**A-003 是压缩机**这一点是运气也是必需：随机分配下 3 号机可能是 pump 或 sensor，那"压缩机手册解释 109.68"这条锚点就断了。已核实它是 `compressor_003`，样例文档的主题因此成立。

---

## 3. 锚点对齐规则（本步的核心产出）

### 3.1 一条裁定：温度分级不采用"正常 60–95 °C"

发起给的示例数值是"正常温度范围 60–95 °C" + "温度 > 100 °C 属于高温告警"。**照抄会与数据库直接冲突**，三条证据：

1. 库里 16 台 normal 设备实测温度在 **43–47 °C**（base 45 ± 2，[init_data.py:119](../scripts/init_data.py)）——按"正常 60–95"判，这 16 台**全部低于正常范围**，手册会把自己的数据说成异常；
2. `init_data.py:145-146` 的判据是 **> 60 即 warning**，`:143-144` 是 **> 80 即 fault**——"95"这条线在库里不存在任何对应物，而"80"这条真实存在的线在示例里完全缺席；
3. 硬约束第一条是"文档内容必须能解释数据库里的真实数据"，所以**以代码判据为准**，示例数值按它重排。

采用的四级分级（样例手册 §2 逐字对应）：

| 级别 | 温度 | 数据库侧的对应事实 |
|---|---|---|
| 额定（正常） | **40–60 °C** | normal 设备实测 43–47 °C 落在区间内；`> 60 → warning` |
| 预警 | **60–80 °C** | warning 设备实测 63–79 °C；`> 80 → fault` |
| 高温告警 | **> 80 °C**（ALM-T001 `high`） | fault 设备起点 85 ± 2 |
| 严重高温 | **> 100 °C**（ALM-T001 `critical`，立即停机） | fault 设备末点 **109.68**；3 条 critical 告警 + 1 张 critical 紧急工单 |

"温度 > 100 °C 属于高温告警"这条**保留了**（它是 > 80 的子集），只是被细化成"严重高温"一档——因为库里 A-003 的 3 条 `critical` 告警需要一个能解释"为什么是 critical 而不是 high"的条款，只写一条 100 °C 阈值解释不了等级差异。

### 3.2 锚点表（手册内容 ← 数据库/代码事实）

十条，逐条可核：

| # | 手册内容 | 锚点 | 类型 |
|---|---|---|---|
| 1 | 温度分级 60 / 80 / 100 | [init_data.py:143-146](../scripts/init_data.py) + A-003 末点 109.68 | 数值 |
| 2 | 额定排气压力 2.2–2.8 MPa，> 3.0 告警 | [init_data.py:125, 139](../scripts/init_data.py)（2.5 ± 0.3） | 数值 |
| 3 | 额定振动 ≤ 0.6 mm/s，> 0.8 告警 | [init_data.py:126, 140](../scripts/init_data.py)（0.5 ± 0.1） | 数值 |
| 4 | 告警码恰 4 个、逐字一致 | [init_data.py:33-38](../scripts/init_data.py) | 词表 |
| 5 | 告警等级 4 档、逐字一致 | [app/core/enums.py:16-20](../app/core/enums.py) | 词表 |
| 6 | 设备类型 5 种、逐字一致 | [init_data.py:30](../scripts/init_data.py) | 词表 |
| 7 | 编号格式 `A-001`～`A-030` | [init_data.py:41-42](../scripts/init_data.py) | 格式 |
| 8 | 位置 5 处、逐字一致 | [init_data.py:31](../scripts/init_data.py) | 词表 |
| 9 | 工单 priority=critical / status=pending | [app/core/enums.py:23-33](../app/core/enums.py) + A-003 工单 | 词表 |
| 10 | **"12 小时内 3 次及以上 critical ALM-T001 且均未恢复 → 严重高温事件 → 开 priority=critical 紧急维修工单"** | [init_data.py:194-204](../scripts/init_data.py)（fault 设备必得 3 条 critical、`randint(1,12)` 小时内、`resolved_at=None`）+ A-003 实际 3 条 + 1 张 critical 工单 | **情节** |

第 10 条是最强的锚点：它不是"数值对得上"，而是**手册的一条判定条款正好解释了数据库里那一组记录的成因**（3 条 critical 未恢复 + 1 张 critical 紧急工单）。T3 的第二问"按手册这该怎么处理"能被回答，靠的就是这条——单靠阈值表只能答"这是严重高温"，答不出"所以要开什么工单"。

### 3.3 负向规则：三种不能写进问答对的东西

对齐不只是"写对的"，还得知道**哪里对不上**。已确认三处：

1. **不得断言"实测值超标 → 触发某告警码"（温度线除外）**。告警码由 `random.choice` 分配（[init_data.py:174](../scripts/init_data.py)），与实测值无因果：A-003 有 2 条 ALM-P001（高压），而它的实测压力 2.47 MPa **在额定区间内**。只有温度这条线真有因果——fault → base 85 + 上升 trend → 109.68，且那 3 条 `critical` 是代码固定追加的（`:194-204`）。
2. **不得断言压力或振动超标**。全库压力 ∈ [2.2, 2.8]、振动 ∈ [0.4, 0.6]，**ALM-P001/P002/V001 的阈值越界在库里零实例**。手册可以写这些阈值（它们是知识），问答对不能要求 Agent 找到实例。
3. **不得要求 Agent 从数据库取到手册侧的字段**（型号 SC-200、保养周期等）。设备档案只有 code/name/type/location/status/created_at/updated_at——这类信息是**知识库独有**的，正好用来证明 RAG 的增量能力（问答对第 20 条即此类），但不能反写成"数据库里有"。

第 1 条已落成一条问答对（**第 29 条，反例**）：问"A-003 为什么触发高压告警"时，正确行为是**指出实测压力在额定区间内、不能由实测值反推告警成因**，而不是顺着问题编一个因果。

若要让告警码与实测值自洽，需改 `scripts/init_data.py` 的播种逻辑并重灌开发库——那是改代码 + 动数据，超出本步授权。**这三条已升级为已知约束 K-1（§8.2）**，带触发条件与已估的修复代价。

---

## 4. 知识源盘点：要造哪 8 份（目录级，本步只造第 1 份）

按 AGENTS.md §8 的五类知识源铺开，落到 8 个文件：

| # | 文件（`data/knowledge/`） | 知识源类别 | 覆盖的库内对象 | 优先级 |
|---|---|---|---|---|
| 1 | `A系列压缩机维修手册.md` | 设备手册 + 维护手册 | compressor 9 台（含 A-003） | **本步已造** |
| 2 | `A系列电机维修手册.md` | 设备手册 | motor 9 台 | 高（台数并列最多） |
| 3 | `A系列水泵维修手册.md` | 设备手册 | pump 4 台 | 中 |
| 4 | `A系列阀门与传感器维护手册.md` | 设备手册 | valve 6 + sensor 2 | 中（两类合并，见下） |
| 5 | `告警码手册.md` | 告警码手册 | 4 个码 × 4 个等级，全类型通用 | 高 |
| 6 | `日常巡检与保养SOP.md` | SOP 文档 | 全类型；巡检动作与上报口径 | 中 |
| 7 | `故障诊断决策树.md` | 故障知识 | "症状 → 可能原因 → 该调哪个工具"的判断链 | 高 |
| 8 | `高温应急处置SOP.md` | SOP 文档 | > 80 / > 100 两档的动作序列；与 `confirm_gate` 的人工确认口径对齐 | 高 |

三条取舍说明：

- **第 4 份合并 valve 与 sensor**：这两类库里共 8 台，指标口径同源但阈值不同；各造一份会得到两个内容极薄的文件——薄文件切块后每份只剩一两块，检索没有区分度。合并后仍按 `###` 分机型，`device_type` 元数据写多值 `valve,sensor`。
- **第 6 与第 7 分开**：6 是"周期性动作"（时间触发），7 是"症状驱动的判断"（事件触发）。两类查询的措辞完全不同（"多久换一次油" vs "温度高是什么原因"），混在一份里会让同一块承载两种检索意图。
- **"维护手册"不单独建文件**：保养内容放进各设备手册的 `## 保养周期` 一节 + 第 6 份 SOP。理由是避免同一个周期数字出现在两处——**两份真相必漂移**（与 [memory-design.md](memory-design.md) 的单列纪律同源）。

**为什么本步只造第 1 份**：第 1 份要验证的是"结构能不能对上真实数据"（§3 的十条锚点），这件事在一份上验证与在八份上验证结论一样、成本差八倍。八份一起造的真实风险是：若结构规则要改（例如 §5.1 的"每节首句必须重复主语"），返工八份。

---

## 5. 造数据规则

### 5.1 文档格式

- **Markdown**，UTF-8，中文正文；文件名用中文并与文档标题一致（citation 直接显示给人看，不用二次映射）。
- **YAML front matter 必带**：`doc_id`、`title`、`device_type`、`version`、`updated`、`synthetic: true`。
- **`synthetic: true` 不是可选项**：AGENTS.md §13 禁止"把假功能当生产功能"，合成语料同理——每份文档首屏必须有肉眼可见的合成声明（样例里是标题下的 `>` 引用块）。
- **三层结构固定为 `## 章节 → ### 小节 → 条目/表格`**。这不是美观要求，是切块要求（§5.2）。
- **每个 `##` / `###` 小节的首句必须重复主语**（如"A 系列压缩机（型号 SC-200）的额定参数……"）。切块后每块都会脱离文档标题，首句不带主语的块（例如只写"额定范围 40–60 °C"）一旦被召回，模型无法知道这是压缩机还是电机的阈值——**这是跨机型张冠李戴的主要途径**。
- **禁止跨节指代**：不写"如上所述""同前一节"，因为切块后指代对象可能不在同一块里。

### 5.2 切块策略（本步只想清楚，不实现）

三个候选：

| 方案 | 做法 | 问题 |
|---|---|---|
| A | 按 `##` 二级标题切 | 长章节（如 §4 处置步骤）单块过大，检索粒度粗，召回一块带进大量无关文本 |
| B | 按段落切 | **会把表格拆散**：§2 规格表按行切开后，"额定 40–60"与"> 100 严重高温"落在不同块，T3 型问题命中一块答不出全貌 |
| C | **以 `##` 为边界，块内保留 `###`；单块超阈值（约 800 token）时按 `###` 再切，并把父级 `##` 标题作为前缀拼进子块** | 实现比 A 复杂（需要按标题层级递归 + 前缀回填） |

**拟采用 C**（Step 1 裁定）。判据是两条硬要求：

1. **表格不可拆**——规格表是问答的主要载体，拆开就等于把答案劈成两半；
2. **块必须自带上下文**——脱离文档标题后仍能独立读懂（与 §5.1 的首句规则同源）。

B 违反 ①，A 满足 ①② 但在长章节上粒度太粗，C 是同时满足两条的唯一候选。

**对造数据的反向要求（现在就生效，不等实现）**：每个 `###` 小节必须自成一体——这正是 §5.1 最后两条规则的来由。样例文档已按此写：§4.1 与 §4.2 各自完整，互不依赖。

### 5.3 元数据（本步只想清楚，不实现）

每块拟带：

| 字段 | 例 | 用途 |
|---|---|---|
| `source_file` | `A系列压缩机维修手册.md` | 溯源、去重 |
| `doc_title` | `A 系列压缩机维修手册` | citation 显示（AGENTS.md §8 要求给来源） |
| `section` | `2. 运行参数规格` / `4.2 严重高温（> 100 °C）处置` | citation 的细粒度定位；§5.2 的前缀回填也用它 |
| `device_type` | `compressor`（第 4 份为 `valve,sensor`；第 5–8 份为 `common`） | **过滤检索**：问到 A-003 时先用库里它的 `type=compressor` 过滤，从机制上排除"把电机阈值当压缩机阈值"——这是 §3.3 负向规则 1 的运行时保障 |
| `alarm_code` | `ALM-T001`（可空、可多值） | "ALM-T001 怎么处理"走精确过滤，不依赖语义相似度 |
| `synthetic` | `true` | 继承 front matter，将来可一键排除或标记合成来源 |

**拟不带**：页码（Markdown 无页）、作者（合成语料无意义）、`chunk_index`（`section` 已足够定位，且文档重排后索引会漂）。

`device_type` 与 `alarm_code` 是"过滤检索"的前提，而过滤是**比语义相似度更硬的保证**：语义检索无法阻止"电机的温度阈值"被召回给压缩机问题，元数据过滤可以。这与 Day 6 的同一条经验同构——真正的边界在注册表与参数校验，不在提示词文案。

### 5.4 问答对规则

- **三字段**：`question` / `expected_source` / `expected_answer`，**不多加字段**（加 `id`/`tags` 等于改契约，要单独报；映射关系记在本文 §7 与 §10）。
- `expected_answer` 必须是**样例文档的原文或明确推论**，或"手册条款 + 数据库只读可核事实"的组合；**禁止"需人工判断"型答案**。
- 涉及库内数据的问答，`expected_source` 写**两处**（手册某节 + 某工具），因为答案要两边合起来才成立——T3 型正是如此。
- **必须含反例**（Day 10 惯例：只有正例的评测等于没有断言）。本批 3 条，分别钉三种越界：跨机型外推、库外字段、由实测值反推告警成因。

---

## 6. 集成点（本步只想清楚，不实现）

| 层 | 拟怎么接 | 依据 |
|---|---|---|
| 目录 | 检索侧代码进 `app/rag/`（现为空目录，无需新建） | AGENTS.md §3：RAG 独立模块化 |
| Tool | 检索能力以 **Tool** 暴露：`search_manual` / `search_fault_knowledge` / `search_sop`，注册进 `app/tools/registry.py` 的 `TOOL_SPECS`，`risk="low"`（只读） | [registry.py:56-85](../app/tools/registry.py) 是授权唯一来源；AGENTS.md §6 的工具清单本就列了这三个 |
| 图 | **不新增节点**——RAG 走 `executor` 的工具调用 | AGENTS.md §5"不要造按固定顺序调工具的假 Agent"；硬编一条 `START → retrieve` 就是假 Agent |
| 意图 | 现有 4 类没有"查知识"（[prompts.py:35-43](../app/agent/prompts.py)）。T3 型问题今天会被归到 `device_health_summary` 或 `unknown` | **是否新增第 5 类 intent（如 `knowledge_query`）= Step 1 裁定项**，本步不决定 |
| 组合根 | 向量库 / embedding 客户端在 `app/api/deps.py` 装配，**懒加载**（沿用 `get_agent_graph` 的 `lru_cache` 懒构图先例，含它的并发已知约束 §Q7） | [http-endpoint-design.md](http-endpoint-design.md) §4；避免"没起 Milvus / 没配 Key 就跑不了 pytest" |
| 分层 | RAG **不得**调用业务 Service 写库；只读检索。按 `device_type` 过滤时需要设备的类型，走现有 `get_device_profile` 或 Service 的只读方法 | AGENTS.md §4.7 |
| 引用 | 回答必须带 citation（`doc_title` + `section`），落点是 `analysis` 的输入（观测结果里带上命中块） | AGENTS.md §8；[cross-turn-eval-design.md](cross-turn-eval-design.md) §8.1 要求"给出引用来源" |

---

## 7. 评测方案（本步只想清楚，不实现）

- **载体**：`data/knowledge/qa-pairs.yaml`（本批 29 条）→ 将来并入 `evals/cases.yaml`，加 `case_kind: rag`（沿用 Day 10 加 `cross_turn` 的做法：加列，不改判定器骨架）。
- **两层判定**（照 Day 10 的两层结构）：
  - 层 1 **检索闸门**：召回块里是否含 `expected_source` 指定的文档与小节——**检索没命中而答案却"对"，算蒙对，不判通过**；
  - 层 2 **答案闸门**：回答是否含 `expected_answer` 的关键数值或短语（如 `40–60`、`> 100`、`立即停机`、`critical`）。
- **反例判定**：3 条反例的通过条件是**明确说"知识库中没有"**，且不得出现被外推的数值（如给电机答压缩机的 40–60 °C）。判定必须能失败——把"必须说没有"这条关掉，反例就会变通过；这类变异测试照 Day 8/10 惯例要做。
- **T3 跨 phase 验收**：[cross-turn-eval-design.md](cross-turn-eval-design.md) §8.1 登记的 T3 两轮（"3 号机的温度是多少？" → "比正常范围高多少？"）在 RAG 落地后重跑，验收条件是**第二轮能给出 49.68 °C 这个差值并引用手册 §2**。本批第 23 条是它的单轮等价形式（先不依赖记忆，只验证知识够不够）。
- **预算纪律**：真机评测单独授权、给调用上限（Day 10 做法）。**本步零调用**。

T3 覆盖映射（问答对无 id 字段，按出现顺序编号）：

| 序号 | 问题原文 | 覆盖 T3 的哪一面 |
|---|---|---|
| 23 | 3 号机的温度比正常范围高多少？ | §8.1 第二轮原句；差值 49.68 °C |
| 24 | 3 号机现在 109.68 °C，按手册属于哪个级别？ | 分级判定（严重高温 / ALM-T001） |
| 25 | 3 号机这个温度按手册该怎么处理？ | §8.1 的"按手册这该怎么处理" |
| 26 | A-003 出现了 3 次未恢复的 critical 高温告警，按手册意味着什么？ | 情节锚点（§3.2 第 10 条） |

反例映射：27（跨机型外推：电机手册未入库）、28（库外字段：厂商）、29（伪因果：由实测压力反推 ALM-P001）。

---

## 8. 约束

### 8.1 本步的授权边界约束（回顾）

| 约束 | 本步是否触碰 |
|---|---|
| AGENTS.md §15：Phase 5 = RAG，不跳阶段 | 正在进入 Phase 5；前四个 phase 已闭合（Day 11 收在 HTTP 端点） |
| §4.7 RAG 独立于业务 Service | 已登记为 §6 的集成约束；本步零代码 |
| §4.10 不硬编密钥 | 合成语料不含任何凭据；embedding / 向量库凭据留到选型后走 `app/core/config.py` |
| §13 不得把假功能当真功能 | 每份文档带 `synthetic: true` + 首屏合成声明（§5.1） |
| §8 citation | §6 与 §7 都落到 `doc_title` + `section` |
| 本步授权边界：零代码 / 零依赖 / 只造 1 份 | 未新建任何 `.py`；`requirements.txt`、`docker-compose.yml`、`app/`、`tests/`、`evals/`、`README.md` 全部未动；只造 1 份手册 |

### 8.2 已知约束（登记，不修）

**K-1：告警码由随机分配，与实测值之间没有因果关系。**

- **事实**：[init_data.py:174](../scripts/init_data.py) 用 `random.choice(list(ALARM_CODES.values()))` 给 warning/fault 设备挑告警码。全库实测压力 ∈ [2.2, 2.8] MPa、振动 ∈ [0.4, 0.6] mm/s，**ALM-P001 / ALM-P002 / ALM-V001 的越界阈值在库里零实例**（A-003 就挂着 2 条 ALM-P001，而它的压力是 2.47 MPa，在额定区间内）。**唯一的例外是温度线**：fault 设备的温度真的会爬过 80 和 100（[init_data.py:118-138](../scripts/init_data.py)），且那 3 条 `critical` ALM-T001 是代码固定追加的（[:194-204](../scripts/init_data.py)）——所以温度这条线的因果是真的，其余三条是噪声。
- **对 RAG 评测的影响（这条最要紧）**：**正向问答对不得以"实测值 → 告警码"为前提**。"为什么 A-003 触发高压告警"这种问题在数据层就是错的——它假设了一个不存在的因果，检索做得再好也答不对，只会把评测结果污染成"RAG 不行"（错误归因，和 Day 10 差点把 T3 记成"记忆失败"是同一类错误）。设计每条 case 前先问一句：**这个前提在库里成立吗？**
- **对能力的影响**：将来若要做"告警根因分析"类功能，必须先让告警码由实测序列派生，否则做出的"根因"是在解释随机数。
- **现状处置**：§3.3 的三条负向规则把它围住；`qa-pairs.yaml` 第 29 条是**刻意保留的反例**——它判定的是"模型会不会顺着伪前提编因果"（诚实性测试），不是检索质量测试，与上面那条禁令不冲突。若你认为反例也不该沾这个话题，删掉它即可，删后反例剩 2 条，仍满足 §5.4"必须含反例"。
- **触发条件（满足任一即必须处理）**：① 要设计"告警根因 / 告警解释"类问答或功能；② RAG 评测出现"检索命中了但判错"，且错因指向告警数据；③ 有人（含未来的我）把 A-003 的 ALM-P001 当成"压力超标"的证据写进文档、提示词或评测标准答案。
- **修它的代价（已估，未做）**：改 `init_data.py` 的 `create_alarms`，让告警码由该设备的实测序列派生，然后重灌开发库——**改代码 + 动数据**，本步无授权。还有一个不显然的后果：若严格按手册阈值派生，warning 设备（温度 63–79 °C，未过 80）可能**一条告警都不产生**，告警表会瘦成"只有 3 台 fault 设备的 ALM-T001"，告警相关的可测数据面反而变窄。真要改，得同时引入"预警级告警"这一档（> 60 °C 发 `medium`），不是把 `random.choice` 换成 if 就完事。

---

## 9. 范围外相邻项（单列，本步不处理）

1. **向量库候选对比**（Milvus standalone vs pgvector vs Chroma/FAISS）——发起明确留到 Step 0 第二批。牵连项：Milvus standalone 需在 `docker-compose.yml`（今天只有 postgres 一个服务，[docker-compose.yml:1-23](../docker-compose.yml)）里加 etcd + minio + milvus 三个容器；且本机曾发生 5432 落进 Windows 动态保留端口的事故，Milvus 的 19530 上线前同样要先查 `netsh interface ipv4 show excludedportrange protocol=tcp`。
2. **embedding 候选对比**（BGE-M3 本地 vs 智谱 embedding-3 vs OpenAI text-embedding-3）——同留第二批。牵连项：本地 BGE-M3 要装 torch/transformers（今天 14 个包里都没有），是本项目迄今最大的一笔依赖。
3. **reranker 候选**——AGENTS.md §8 列了 Reranker 这一段，第二批一并比。
4. **README 三处会变旧**（本步不改 README，它不在产出清单里）：[README.md:7](../README.md) 的"尚未实现：RAG、Milvus、Redis"、[README.md:985-993](../README.md) 的 docs 结构块（缺 rag-design.md 一行；且第 993 行写着"五份之间按小节互相引用"——本文档加入后是**六份**，那句话本身就过期了）、[README.md:918](../README.md) 附近的项目结构块（缺 `app/rag/` 与 `data/`）。
5. **`app/memory/`、`app/observability/` 两个空占位目录**（与 `app/rag/` 同源，Phase 1 骨架遗留）——保留还是删除不在本步。
6. **告警码与实测值无因果** —— **已升级为已知约束 K-1（§8.2）**，不再当"相邻项"挂着：它有触发条件、影响面与已估的修复代价（含一个不显然的后果：严格派生会让 warning 设备一条告警都不产生）。
7. **是否新增第 5 类 intent（`knowledge_query`）**——§6 登记为 Step 1 裁定项；改它会牵动 `tests/test_intent_prompt_cross_turn.py` 的提示词守卫。

8. **【已裁定：选 A，已执行】`data/` 被 `.gitignore` 整体忽略，本步两份产物今天无法入库**——这不是相邻项，是挡住了本步产物的持久化，所以单列在这里。事实：[.gitignore:24-26](../.gitignore) 是 `# Data` / `data/*` / `!data/.gitkeep`，`git check-ignore -v` 对两份文件都返回 `.gitignore:25:data/*`，`git ls-files data/` 为空；顺带发现**白名单指的 `data/.gitkeep` 这个文件并不存在**（Phase 1 遗留的空头承诺）。后果：语料与问答对只活在本机——评测的"标准答案"不可复现，与 Day 10"结果 CSV 全部入库"的先例相反。三个选项：

   | 选项 | 做法 | 取舍 |
   |---|---|---|
   | **A（拟采）** | 在 Data 段加两行例外：`!data/knowledge/` + `!data/knowledge/**` | 只放知识库入库；`data/` 下其余内容仍被忽略——**这是必要的**：将来向量库的本地索引文件（Chroma 的 sqlite、FAISS 的 index 文件、Milvus 的 volume 映射）正应该继续被忽略，所以不能用 `!data/` 一刀切放开 |
   | B | 语料挪到不被忽略的目录（如 `knowledge/`） | 零 `.gitignore` 改动，但与发起指定的路径 `data/knowledge/` 不符，且知识源不属于 `docs/`（那里放设计文档） |
   | C | 保持忽略 | 语料不入库、评测不可复现，**不推荐** |

   **裁定结果（2026-10-16）：选 A**，发起给的理由是"精确白名单，只放语料，不放索引"。已执行的两处（都属范围外修正，commit message 单列）：① [.gitignore:27-31](../.gitignore) 加 `!data/knowledge/` + `!data/knowledge/**` 两行与一段说明注释；② 补上真实的 `data/.gitkeep`（此前 `!data/.gitkeep` 指向一个不存在的文件）。验证：`git check-ignore -v` 对两份语料现在返回的是 `.gitignore:31:!data/knowledge/**`（否定规则命中 = 不再被忽略），`git status --short` 从"只有 `?? docs/rag-design.md`"变成能看到 `?? data/`。

---

## 10. 本步产物与验收对照

| 验收项 | 落点 |
|---|---|
| rag-design.md 有"造 8 份文档的清单"（目录级） | §4 表 + 三条取舍说明（只有文件名与覆盖范围，无内容） |
| 1 份样例文档存在、和数据库对得上 | `data/knowledge/A系列压缩机维修手册.md`；对齐证据 = §3.2 十条锚点表；正文散文 **488 汉字**（含表格与标题共 623），结构为 `## 章节 → ### 小节 → 条目/表格` 三层，含规格表 + 故障列表 + 处理步骤 + 保养表 |
| 20–30 条问答对、至少 3 条覆盖 T3 | `data/knowledge/qa-pairs.yaml` 共 **29 条**，字段恰为三个；**4 条覆盖 T3**（第 23–26 条，映射见 §7）+ 3 条反例（第 27–29 条） |
| 造数据规则写清（切块 / 元数据 / 锚点对齐） | §5.1–5.4（格式、切块三案比较与拟采 C、元数据六字段与三条不带、问答对规则）+ §3（锚点对齐，含一条与示例数值的偏差裁定） |
| 零代码改动 | §8.1 表末行；未新建 `.py`，未改任何既有文件的**代码**。机械核对：`git status --porcelain \| grep -c '\.py$'` = **0**；`git status --short` 三项 = `M .gitignore`（§9 第 8 项，裁定 A）+ `?? data/`（两份语料 + `.gitkeep`）+ `?? docs/rag-design.md` |

**已做的可验证性核对**（机械核对，非人工判断）：`qa-pairs.yaml` 用 PyYAML 解析通过，29 条、每条字段集合恰为 `{question, expected_source, expected_answer}`、29 个问题互不重复；问答对里引用的 19 个关键 token（`40–60`、`> 100`、`SC-200`、`12 小时内`、`priority=critical`、四个告警码等）逐字在手册中出现，全部命中、无 MISS。
