# M-9：生产 Checkpointer 持久化设计（PostgresSaver）

**状态：Day 16 M-9 代码已落地；Day 17 补 G-3 并发确认锁与 G-9 存储层错误矩阵。专项测试 8 passed（4 条 M-9 + 4 条 G-9）、全量 524 passed；真实两进程 uvicorn 重启验证已于 2026-10-25 通过（8 次调用，PID 5760/24544；HITL 跨重启真机未跑，预算已用满）；G-3 并发 confirm 真机冒烟一 200 一 409（PID 14536，3 次调用）。**

本文只回答一件事：**把 LangGraph 的 checkpoint 从进程内 `MemorySaver` 换成 PostgreSQL 持久化，同时不拖慢 70+ 既有测试。** 决策是方案 A：官方 `langgraph-checkpoint-postgres` + `psycopg3` + `AsyncPostgresSaver`。生产由 FastAPI lifespan 装配，测试默认仍是 `MemorySaver`。

配套文档：[docs/hitl-design.md](hitl-design.md)（HITL 的 pending 语义）、[docs/http-endpoint-design.md](http-endpoint-design.md)（`thread_id` 与 404 的原契约）、[docs/memory-design.md](memory-design.md)（Day 9 的 checkpoint 载体选择）。本文不重复这些文档的推导，只记录 M-9 改变的部分。

---

## 1. 结论先行

| 问题 | 结论 |
|---|---|
| 选哪个后端 | PostgreSQL；官方 `AsyncPostgresSaver`，不自研 SQLAlchemy saver |
| 生产怎么装 | `app/main.py` 的 lifespan 打开 `AsyncConnectionPool` → `AsyncPostgresSaver` → `await setup()` |
| 测试怎么跑 | 默认 `MemorySaver`；只有 `tests/test_postgres_checkpointer.py` 显式连测试库 |
| 表谁建 | `setup()` 自建 `checkpoints` / `checkpoint_writes` / `checkpoint_blobs` / `checkpoint_migrations`，**不走 Alembic** |
| 重启后旧 thread | 之前写入过 checkpoint 的 thread，恢复 history 与 HITL pending，不再 404（桩测 + 2026-10-25 真实两进程验证） |
| 什么时候还 404 | 该 `thread_id` **从未写入过 checkpoint**（含首次从 `MemorySaver` 切换过来、旧进程里的 thread） |
| Windows 怎么启动 | `python scripts/run_server.py`；直接 `uvicorn app.main:app` 会在 lifespan 启动时被守卫拒绝（`RuntimeError`），绕过守卫才会超时 |
| 真机重启验证 | **已通过（2026-10-25）**：两进程、8 次调用；第二轮 HTTP 200 且答案含“3号机”；HITL 跨重启真机未跑（8/8 预算），桩测覆盖 pending 跨实例 |

**不在本文范围**：Redis、checkpoint TTL/归档、chat 路径的会话锁、exactly-once、真实设备控制、鉴权。G-3 的 confirm/cancel 并发已由 Day 17 的事务级 advisory lock 处理（见 §8.4），chat+confirm 竞态另登记为 G3-5；G-5/G-8 与鉴权仍是既有缺口，M-9 没有顺手扩大范围。

---

## 2. 要解决的问题与验收口径

Day 9 选 `MemorySaver` 时，边界写得很清楚：记忆在请求间存续，进程重启即丢。Day 11 接 HTTP 后这条边界变成生产问题：

- 重启后旧 `thread_id` 一律 404，客户端只能重开会话；
- HITL 的 pending 只活在内存里，进程重启后“人工确认”无法继续；
- 多 worker 各自一份内存，同一 thread 落到不同 worker 会表现为“记忆时有时无”。

M-9 设计上闭合**单进程重启后的 history 与 HITL pending 恢复**；桩测 + 真实两进程普通轮已验证，HITL 跨重启真机待下一次预算。验收口径：

1. 生产路径不再用 `MemorySaver`；
2. 已有 70+ 依赖 `MemorySaver` 的测试不连 checkpoint 库、不被拖慢；
3. 重启前后同一 `thread_id` 能读回 history；HITL pending 的 `approval_id` / `call_id` 不丢；
4. 失败要 fail-closed，不允许静默退回内存（否则“持久化”会变成看运气）；
5. 404 语义变化必须写进 README 与 API 说明，不能让客户端按旧契约猜。

---

## 3. 方案 A：官方包 + psycopg3

### 3.1 三案对比

| 方案 | 内容 | 裁定 |
|---|---|---|
| **A（选中）** | `langgraph-checkpoint-postgres` + `psycopg[binary]` + `psycopg-pool`，生产 `AsyncPostgresSaver` | 官方维护 schema、迁移、序列化与异步池；自研代码最少 |
| B | 用 SQLAlchemy/asyncpg 自己实现 `BaseCheckpointSaver` | **不选**。要自己复刻 checkpoint 表结构、版本迁移、blob/write 语义与 `interrupt()` 兼容性；一旦 LangGraph 升级，维护面比业务代码还大 |
| C | 继续 `MemorySaver`，或换 Redis | **不选**。C 不闭合 G-4 的重启恢复；Redis 是第二个新后端，且 checkpoint 的强一致/事务语义不如 PG 直接 |

选 A 的关键理由不是“官方”两个字，而是 **checkpoint 的表结构与迁移属于 LangGraph 的内部契约**。自研 saver 等于把这套契约复制一份，之后每次 LangGraph 升级都要人工对表。

### 3.2 依赖单列

`requirements.txt` 新增三行，刻意不藏进某个 extras：

```text
langgraph-checkpoint-postgres>=3.2
psycopg[binary]>=3.3
psycopg-pool>=3.3
```

本机实际安装版本（2026-10-24 核对）：

| 包 | 版本 | 作用 |
|---|---|---|
| `langgraph-checkpoint-postgres` | 3.2.0 | `AsyncPostgresSaver`、checkpoint SQL 与迁移 |
| `psycopg[binary]` | 3.3.6 | psycopg3 异步驱动 |
| `psycopg-pool` | 3.3.3 | `AsyncConnectionPool` |
| `langgraph` | 1.2.15 | 既有依赖，checkpoint 接口的版本基线 |

三条单列的理由：

- `psycopg3` 与 SQLAlchemy 的 `asyncpg` 是**两套驱动栈**，不能复用 `database_url`（`postgresql+asyncpg://...`）或 SQLAlchemy 的 Engine/池；
- 将来移除或升级时，三条依赖在 diff 里可见，不会因为藏在 extras 里被忽略；
- 版本下限跟官方包要求对齐；真正的兼容性以 `pip` 解析结果和测试为准，不在文档里写死补丁版本。

### 3.3 两个 DSN

`app/core/config.py` 保留原有 `database_url`（SQLAlchemy + asyncpg），新增：

- `postgres_conninfo`：生产库的 psycopg3 DSN；
- `test_postgres_conninfo`：测试库的 psycopg3 DSN。

两者都是 `postgresql://...`，且用户名/密码用 `quote_plus` 显式 percent-encode，避免密码里的 `@` / `:` 把 DSN 拆坏。**不要**把 `postgresql+asyncpg://` 直接传给 psycopg——驱动名不是 SQLAlchemy 的方言前缀，psycopg 不认识。

---

## 4. 双轨：`setup()` 与 Alembic 各管一段

### 4.1 四张表

`AsyncPostgresSaver.setup()` 在 3.2.0 里执行 10 条迁移（v0..v9），建出：

| 表 | 作用 | 主键 |
|---|---|---|
| `checkpoints` | 每个 checkpoint 的元数据与通道版本 | `(thread_id, checkpoint_ns, checkpoint_id)` |
| `checkpoint_blobs` | 通道值的序列化数据 | `(thread_id, checkpoint_ns, channel, version)` |
| `checkpoint_writes` | 节点写入（pending writes） | `(thread_id, checkpoint_ns, checkpoint_id, task_id, idx)` |
| `checkpoint_migrations` | LangGraph 自己的迁移版本账本 | `v` |

同时建三个按 `thread_id` 的索引：`checkpoints_thread_id_idx`、`checkpoint_blobs_thread_id_idx`、`checkpoint_writes_thread_id_idx`。`setup()` 幂等：表/索引已存在则跳过，迁移按 `checkpoint_migrations` 的最大版本继续向前。

`setup()` 的迁移包含 `CREATE INDEX CONCURRENTLY`。这不是风格问题：**连接必须 autocommit**，否则 PostgreSQL 会拒绝在事务块里执行并发建索引。`app/core/checkpointer.py` 把这些连接参数放进池的 `kwargs`，不是为了性能调优。

### 4.2 为什么不让 Alembic 管

业务表的 schema 由 Alembic 管；checkpoint 表的 schema 由 LangGraph 包管。这是刻意的双轨：

- `setup()` 是包作者提供的唯一受支持入口，迁移内容与 `AsyncPostgresSaver` 的 SQL 同步演进；
- 把 10 条迁移抄进 `alembic/versions/` 会产生第二份 schema 源，包升级后两份必然漂移；
- 包自己的 `checkpoint_migrations` 已经记录了版本，Alembic 再记一次没有收益。

代价必须写清楚：

1. **`alembic check` / `--autogenerate` 可能把四张表当成 metadata 之外的额外表。** 当前 `alembic/env.py` 没有 `include_object` 过滤，因此不要据此生成 `drop_table` 迁移；这与既有的 `idx_device_histories_device_timestamp` 误报是同一类问题，但对象不同。
2. **应用启动需要 DDL 权限。** 生产若把“建表/建索引”与“日常 DML”分成两个角色，`setup()` 需要前者；否则启动失败。当前开发环境用同一个库用户，未做角色拆分。
3. **备份/恢复必须包含这四张表。** 它们不在 Alembic 链里，但和业务表在同一个 PostgreSQL 库；只备份业务表的 runbook 会丢会话与 pending。
4. **包升级是“向前迁移”，没有 downgrade。** 回退 Python 包版本不保证旧代码能读新 schema；升级前应备份，升级窗口内不要回滚包版本而不恢复库。

### 4.3 首次切换没有数据迁移

`MemorySaver` 的数据在进程内存里，进程退出即消失，**无法迁移到 PostgreSQL**。因此第一次切到 PostgresSaver 时：

- 旧进程里的 `thread_id` 全部不存在于新库，带旧 `thread_id` 的请求会 404；
- 这在实践上不构成额外回归——旧进程重启本来就会丢这些 thread；
- 切换后新写入的 thread 才开始享受跨重启恢复。

---

## 5. lifespan、连接池与组合根

### 5.1 生命周期

`app/core/checkpointer.py` 的 `postgres_checkpointer_lifespan(conninfo=None)`：

1. 读 `settings.postgres_conninfo`（测试可显式传 `settings.test_postgres_conninfo`）；
2. 在 Windows 上拒绝 `ProactorEventLoop`，给出可读错误而不是等 30 秒；
3. `AsyncConnectionPool(..., open=False, min_size=1, max_size=5, kwargs={"autocommit": True, "prepare_threshold": 0})`；
4. `await pool.open()` → `await pool.wait()`；
5. `AsyncPostgresSaver(pool)` → `await saver.setup()`；
6. `yield saver`；
7. `finally: await pool.close()`。

`app/main.py` 的 lifespan 在 `yield` 前调用 `set_agent_checkpointer(saver)`，退出时先 `reset_agent_checkpointer()`，再由上下文管理器关闭池。顺序很重要：先恢复 `MemorySaver` 并清构图缓存，避免关闭后的池被后续直接构图引用。

`app/api/deps.py` 的 holder 默认是 `MemorySaver`；`set_agent_checkpointer()` 会 `get_agent_graph.cache_clear()`，让下一次请求用新 saver 重新构图。`get_agent_graph` 是 `lru_cache`，不清缓存就会继续用旧图。

### 5.2 参数与代价

| 参数 | 值 | 理由与边界 |
|---|---|---|
| `min_size` | 1 | 单进程演示；启动时至少建一条连接，尽早暴露 DSN/权限问题 |
| `max_size` | 5 | 当前并发量的保守上界，不是压测结论；超过后请求排队，默认 `timeout=30s` 后 `PoolTimeout` |
| `autocommit` | `True` | `setup()` 的 `CREATE INDEX CONCURRENTLY` 要求；saver 的 SQL 也按此假设 |
| `prepare_threshold` | 0 | 与官方 `from_conn_string` 一致：语句首次执行即准备（不是“禁用 prepare”；禁用是 `None`）。未来接 PgBouncer 要重新评估 |
| `open` | `False` | 先构造再 `await pool.open()`，避免在构造函数里隐式建连 |

**fail-closed**：连接失败、`pool.wait()` 超时、`setup()` 失败都会让应用启动失败，不会静默退回 `MemorySaver`。代价是 PostgreSQL 不可用时 `/health` 也不可用；这是有意的取舍——静默退回内存会让“持久化已启用”变成不可观测的谎言。

**没有做的调优**：池大小、`timeout`、`max_lifetime`/`max_idle` 都保持默认；没有 Prometheus 指标，也没有 pool 饱和度告警。这些留到有真实并发数据时再定，不凭感觉写数字。

还有一个容易误读的点：`AsyncPostgresSaver` 内部持有 `asyncio.Lock`，**同一 saver 实例的 checkpoint 操作是串行的**。池的 `max_size=5` 是连接上限，不等于 5 路 checkpoint 并发；当前单进程演示可接受，高并发前需要重新评估。

### 5.3 测试为什么还是 MemorySaver

`httpx.ASGITransport` 不会运行 FastAPI lifespan；`TestClient` 也只在上下文管理器内运行 lifespan。因此：

- 70+ 既有用例继续走 `app/api/deps.py` 的默认 `MemorySaver`，不连 checkpoint 库、不依赖 PG 的 checkpoint 表；
- 只有 `tests/test_postgres_checkpointer.py` 显式调用 `postgres_checkpointer_lifespan(settings.test_postgres_conninfo)`；
- `tests/conftest.py` 在 pytest-asyncio 创建 session 级事件循环之前设置 `WindowsSelectorEventLoopPolicy`，让 psycopg 与既有的 asyncpg 用例都能跑。

这是**双轨测试**，不是“测试没覆盖生产”。生产独有的装配点由第 3 条 lifespan 测试用假 saver 钉住；真正的 PostgreSQL 行为由前两条钉住。剩余风险是“桩测覆盖不到真实两进程”，见 §8。

---

## 6. 404 语义变化

实现没有改路由，只是 checkpointer 换了。`app/api/routes/agent.py` 的 `_snapshot_or_404()` 仍然是：

```python
snapshot = await graph.aget_state(_config(thread_id))
if not snapshot.values:
    raise NotFoundError("Session", thread_id)
```

变化在 `aget_state()` 的背后：

| 时点 | `MemorySaver`（Day 9–15） | `AsyncPostgresSaver`（M-9 起） |
|---|---|---|
| 进程内已跑过一轮 | 有 values，续轮正常 | 有 values，续轮正常 |
| 进程重启后带旧 thread | values 为空 → **404** | 从 PostgreSQL 读回 values → **不再 404**（桩测 + 真实两进程验证） |
| 从未写入过 checkpoint | 404 | 404 |
| 首次从 MemorySaver 切换 | — | 旧内存 thread 无法迁移 → 404 |
| checkpoint 表被清空/丢失 | — | 重启时 `setup()` 重建空表 → 该 thread 变成“从未写入” → 404；运行中丢表/数据库不可用则查询失败（5xx），不是 404 |

因此 README 的 API 说明必须从“合法但不存在（含进程重启后）→ 404”改成：

> `thread_id` 合法但**从未写入过 checkpoint** → 404；进程重启前已成功跑过的 thread 会恢复，不再因重启而 404（桩测 + 真实两进程验证）。

客户端不能再把 404 当成“进程重启了”的同义词。404 仍是一个枚举信号；**Day 17 已用真实 PostgresSaver HTTP 矩阵钉住 404/409/500 语义（G-9/O-2 闭合，见 §8.4）**。它不是鉴权边界；`thread_id` 在无鉴权阶段仍是访问凭据。

另一个容易混淆的点：`GET /api/v1/agent/threads/{thread_id}/runs` 的“未知 thread 返回空列表”**没有变**。它查的是 `agent_runs`/`agent_events`，不是 checkpoint 表。一个 thread 可能能从 checkpoint 恢复，但 run 记录为空（例如观测写入失败 fail-open，或该轮未启用观测），这不是 404。

---

## 7. Windows：Proactor 与 Selector

Windows 上 Python 3.12 默认事件循环是 `ProactorEventLoop`；psycopg3 的异步连接不支持它。直接：

```bash
uvicorn app.main:app
```

直接 `uvicorn app.main:app` 会在 lifespan 启动阶段被 `_reject_proactor_loop()` 拦下并抛 `RuntimeError`；如果绕过这道守卫，psycopg 才会在 `pool.wait()` 上等到默认 30 秒 `PoolTimeout`，错误信息不直接指向事件循环。

工作路径：

```bash
python scripts/run_server.py
```

`scripts/run_server.py` 在导入 uvicorn 之前执行：

```python
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
```

**只设 policy 不够**：uvicorn 0.54 的 `uvicorn.loops.asyncio.asyncio_loop_factory` 在 Windows 上会直接返回 `ProactorEventLoop`，绕过 policy。脚本因此还传了自定义 loop factory：

```python
def selector_loop_factory(use_subprocess: bool = False) -> asyncio.AbstractEventLoop:
    return asyncio.SelectorEventLoop()

uvicorn.run(
    "app.main:app",
    host=settings.host,
    port=settings.port,
    reload=False,
    loop="scripts.run_server:selector_loop_factory",
)
```

注意脚本当前**没有启用 reload**：开发时要热重载，需要另找支持在 reload 子进程里设置 Selector 的启动方式，不能直接把 `--reload` 加回裸 `uvicorn` 命令。

其他入口的约束：

- `tests/conftest.py` 在 pytest-asyncio 建 loop 前设置同一个 policy；
- `app/core/checkpointer.py` 在 lifespan 里检测到 `ProactorEventLoop` 会直接抛 `RuntimeError`，把“30 秒超时”变成“启动即报清楚原因”；
- IDE 的 Run 配置、`python -m uvicorn`、自定义 `asyncio.run()` 都可能绕过脚本；这类入口需要自己设置 policy。

Linux/macOS 默认事件循环是 Selector/Epoll，`uvicorn app.main:app --reload` 可以直接用。

---

## 8. 测试策略与证据

### 8.1 四条专项桩测

`tests/test_postgres_checkpointer.py`，4 passed（2026-10-25 复跑，2.94s）：

| 用例 | 钉住什么 |
|---|---|
| `test_postgres_saver_restores_history_across_instances` | saver1 写入一轮后关闭池；saver2（新池、新实例）读回同一 `history` / `final_answer`，证明恢复源是数据库而不是进程内存 |
| `test_postgres_saver_keeps_hitl_pending_across_instances` | HITL 提案停在 `interrupt()`；换 saver 实例后 `interrupts` 仍为 1，`tool` / `args` / `approval_id` / `call_id` 不变，证明 pending 随 checkpoint 持久化 |
| `test_lifespan_installs_and_resets_checkpointer` | 真实 lifespan 用假 saver 验证：yield 期间 deps 持有 `PostgresSaver`；退出后恢复 `MemorySaver`，且不是同一个对象 |
| `test_reject_proactor_loop_error_mentions_run_server` | Windows 上 mock Proactor loop，守卫立即抛 `RuntimeError`，消息含 `scripts/run_server.py` |

前两条使用 `ForbiddenSessionFactory`：一旦暂停/恢复路径碰业务数据库，立即 `AssertionError`，避免“测试通过但其实调了业务库”。第二条只验证 pending 跨实例**可读**（`approval_id` / `call_id` 不变），没有在第二个实例上执行 `Command(resume)`；跨实例 resume 属于真实两进程验证的一部分（本次真机预算用满，未跑）。

### 8.2 全量

- M-9 前：513 passed；
- M-9 新增 4 条后：**517 passed, 0 failed, 0 skipped**（2026-10-25 复跑，24.96s）；
- Day 17 新增 7 条（`test_thread_lock` 3 + G-9 矩阵 4）后：**524 passed, 0 failed, 0 skipped**（2026-10-25）；
- 70+ 既有用例继续 `MemorySaver`，不连 checkpoint 库；这是双轨的预期结果，不是遗漏。

### 8.3 桩测不能证明什么

桩测的两个 saver 实例在**同一个进程、同一个事件循环**里，只是两个独立的池/实例。它不能证明：

- 真实 uvicorn 进程 A 退出、进程 B 启动后的恢复（操作系统进程边界、端口释放、启动顺序）；
- HTTP 层在重启前后的实际响应（404/200/409、`thread_id` 传递）；
- Windows `run_server.py` 在真实启动路径上不会退回 Proactor；
- 真实模型下 HITL 的 `approval_id` 在 HTTP 响应丢失/重放时的行为。

这些必须用真实两进程验证，见下节。

### 8.4 Day 17 增补：G-3 并发锁与 G-9 存储层矩阵

**G-3（部分闭合）**：`app/api/routes/agent.py` 在 checkpointer 是 `AsyncPostgresSaver` 时，于 confirm/cancel 的主体之前，用注入的 SQLAlchemy `AsyncSession` 在自己开启的事务里执行 `pg_try_advisory_xact_lock(hashtextextended(:thread_id, 0))`。选 xact 而非 session 锁，是为了让事务提交/回滚自动释放，避免池化连接把锁带走。抢锁失败返回 409 `{"code": "confirmation_in_progress", "message": "该会话正在处理另一个确认，请稍后重试"}`；既有 404/409 的 detail 形状不变。`MemorySaver`/假图路径不加锁，既有 DB-free 测试不受影响。启动时 `checkpointer.py` 断言 `database_url` 与 `postgres_conninfo` 的 host/port/database 一致，避免“锁在 A 库、checkpoint 在 B 库”。

- `tests/test_thread_lock.py` 3 条：真实 PostgresSaver + 真实 ASGI；慢速 analysis 让并发 confirm 稳定一胜一败，断言 `[200, 409]`、409 code、模拟工具只执行一次、LLM 请求数 3；另两条钉同库断言的正/反例。
- 真机冒烟：PID `14536`，thread `14a7320b39c24fc9a1e8fea33f80d3a3`，3 次调用；一 200（3 号机停机模拟结果）一 409 `confirmation_in_progress`；证据 `evals/results/day17-g3-concurrency-20261025.json`。
- **仍未证**：多 uvicorn worker 的真实压测；`/chat` 与 confirm 的并发（G3-5）。

**G-9 / O-2（已闭合，测试/文档层）**：`tests/test_postgres_checkpointer.py` 由 4 条增至 8 条，新增的真实 PostgresSaver HTTP 矩阵：

1. 未知 thread 的 chat → 404，且 `saver.aget_tuple` 为 `None`（404 没有隐式建 checkpoint）；
2. 正常 chat 200 → 无 pending 的 confirm 409 → `adelete_thread` 后 confirm 404（正控制 + 删除后 404）；
3. 未知 thread 的 confirm/cancel 均 404，且无 checkpoint 写入；
4. 关闭 checkpoint 池后 confirm → **500** `Internal server error`（不是 404）；用 `raise_app_exceptions=False` 让通用异常处理器返回固定文案。

这些测试只证明当前 schema/驱动的 HTTP 契约；更换 checkpointer 或升级 checkpoint 包后需重跑。

---

## 9. 真实两进程验证：已通过（2026-10-25）

### 9.1 实际执行

为按 8 次预算计数，使用临时包装调用 `scripts/run_server.main()`（生产脚本本身未改）；每次真实 `create` 追加一行计数，两个进程各硬上限 5 次。

| 进程 | PID | 动作 | 时间（UTC） | 调用数 |
|---|---|---|---|---|
| A | `5760` | 启动 → POST “3 号机怎么样？” → 强制退出并确认 `still_running=false` | 启动 07:22:14；kill 07:22:47 | 4 |
| B | `24544` | 重启 → 带同一 `thread_id` POST “那台机器最近有异常吗？” → 强制退出 | 启动 07:22:54；kill 07:23:29 | 4 |

**实际响应**：

- 第一轮 HTTP 200，`answer_status=ok`，thread `d8177be1c8a84916b71ead2eb1723933`；答案：`3号机当前状态为故障（fault），最新温度109.68，最新压力2.47，近期告警次数6次，活跃工单数量1个。`
- 第二轮 HTTP **200**（不是 404），`answer_status=ok`，同一 thread；答案：`3号机有异常，当前状态为故障（fault），最新温度109.68，最新压力2.47，近期告警次数6次，有1个活跃工单。`

### 9.2 判定

- 两轮均 HTTP 200；第二轮不是 404；答案含“3号机”（等价表述）。**核心证据不是“没 404”**：第二轮把“那台机器”解析成 3 号机，说明 history/指代恢复后仍指向同一设备。
- 两进程合计 **8 次**，目标 8 / 硬上限 10，未超额。
- 说明 history 从 PostgreSQL 恢复，不是从进程内存；Windows `run_server` 的真实启动路径也验证通过。
- **HITL 跨重启真机未跑**：8 次预算已用满；跨实例 pending 由桩测第 2 条覆盖，真实 `Command(resume)` 待下一次预算。
- 证据：`evals/results/m9-restart-20261025.json`（含 PID、kill 时间、两轮响应与 checks）。

**边界**：本次是普通轮（intent + 工具 + analysis）的重启恢复，不是 HITL pending 的真实跨进程 resume；不要把“普通轮已验证”扩写成“HITL 重启已验证”。

---

## 10. 风险登记（M9-1..M9-10）

| 编号 | 风险 | 触发/影响 | 当前处置 |
|---|---|---|---|
| M9-1 | **双驱动 DSN 混用**：SQLAlchemy 用 `postgresql+asyncpg://`，psycopg3 只认 `postgresql://`；密码特殊字符未编码会拆坏 DSN | 复制 `database_url` 给 saver；或密码含 `@`/`:` | 新增 `postgres_conninfo` / `test_postgres_conninfo`，用户名密码 `quote_plus`；不复用 Engine/池 |
| M9-2 | **Windows Proactor 不兼容**：psycopg 异步连接在 ProactorEventLoop 上失败；当前 lifespan 守卫会立即抛 `RuntimeError`，绕过守卫才会表现为约 30 秒 `PoolTimeout` | 直接 `uvicorn app.main:app`、IDE Run、自定义 `asyncio.run` | `scripts/run_server.py` 设 policy + 自定义 Selector loop factory；`tests/conftest.py` 设 Selector；lifespan 检测到 Proactor 直接抛 `RuntimeError` |
| M9-3 | **setup/Alembic 双轨漂移**：四张表不在 Alembic metadata；`alembic check/--autogenerate` 可能提议 drop；生产 DDL 权限/备份 runbook 未覆盖 | 自动生成迁移、只备份业务表、用只读账号启动 | 文档化双轨；禁止据误报生成 drop；备份包含四表；`setup()` 由包管理 |
| M9-4 | **池生命周期与容量**：min 1/max 5、默认 30 秒等待；启动 fail-closed；`AsyncPostgresSaver` 绑定创建时的事件循环，且内部 `asyncio.Lock` 串行化 checkpoint 操作 | 高并发、DB 慢、跨 loop 复用 saver、强制 kill | 池在 lifespan 内开/关；退出先 reset holder 再 close；未做压测与池指标 |
| M9-5 | **404 语义变化**：重启后旧 thread 恢复、不再 404（桩测 + 真实两进程验证）；首次切换时旧 `MemorySaver` thread 仍 404；客户端若把 404 当“重启”会误判 | 客户端重试/新会话策略、监控告警 | README/API 说明改为“从未写 checkpoint 才 404”；404 仍不是鉴权 |
| M9-6 | **checkpoint 表增长**：每轮写 `checkpoints`/`blobs`/`writes`，无 TTL、无归档、无清理端点 | 长期运行、线程不确认、备份变大、查询变慢 | 登记为 G-8；`adelete_thread()` 可用但未暴露；清理脚本只清 run/memory，不清 checkpoint |
| M9-7 | **HITL 跨实例与并发**：pending 持久化不等于串行安全；执行后、checkpoint 前崩溃可能重复 | 多客户端确认、多 worker、真实控制工具 | Day 17 起 confirm/cancel 在 PostgresSaver 下用事务级 advisory lock 串行化（409 `confirmation_in_progress`）；`/chat` 不锁 → G3-5；G-5 未闭合，真实控制必须用 `approval_id` 幂等 |
| M9-8 | **序列化与版本耦合**：state 值必须可被 saver 序列化；LangGraph/checkpoint 包升级会改 schema/格式；迁移只向前 | 引入自定义对象、升级依赖、回滚包版本 | state 只放 JSON 友好值；升级前备份/测试；G-12 仍适用 |
| M9-9 | **测试双轨漂移**：70+ 用例继续 `MemorySaver`，生产独有的 pool/setup/Proactor/HTTP 重启路径只有 8 条专项测试（4 M-9 + 4 G-9），且 HITL 真实跨进程 resume 未跑 | 没有 PostgreSQL 的 CI、只跑逻辑测试、误以为全绿等于生产可用 | 8 条专项测试需 PG；普通轮真实两进程已验证；HITL 真机 resume 待下一次预算；不把桩测写成 HITL 重启已验证 |
| M9-10 | **数据安全/运维**：checkpoint 含用户原话、回答、工具参数与 pending 审批载荷；无加密、无 TTL、无访问控制；DSN 含凭据 | 合规、越权读取、备份泄露、DB 故障 | 与业务库同信任边界；不打印 DSN；鉴权/TTL/加密留待后续；备份与恢复演练包含四表 |

**O-2（存储层 404 覆盖缺口）：已闭合（Day 17）**。此前 404 证据分两层——`test_api_agent` 的 404 用 fake graph，不经过 PostgresSaver；真实两进程只证明“已存在 thread 重启后 200 + 指代恢复”。Day 17 在 `tests/test_postgres_checkpointer.py` 增加 4 条真实 PostgresSaver HTTP 用例：未知 thread → 404 且 `aget_tuple is None`；正常 200 → 无 pending 409 → `adelete_thread` 后 404；confirm/cancel 未知 thread 均 404；checkpoint 池关闭 → 500。**仍未覆盖**：DB 启动失败（lifespan fail-closed）的真实进程验证、其他 checkpointer/schema 的迁移后重跑；更换实现时必须重跑该矩阵。

风险之间的关系：M9-3/M9-6/M9-10 是“持久化之后才显形”的运维问题；M9-4/M9-7 是“多进程/并发”问题；M9-1/M9-2/M9-9 是“本机与测试环境”问题；M9-5/M9-8 是“契约与升级”问题。

---

## 11. 验收清单与未完成项

已落地：

- [x] `app/core/checkpointer.py`：池 + saver + `setup()` + Proactor 守卫；
- [x] `app/main.py`：lifespan 装配，退出恢复 holder；
- [x] `app/api/deps.py`：默认 `MemorySaver`，setter/resetter，清构图缓存；
- [x] `app/core/config.py`：psycopg3 DSN（生产/测试）；
- [x] `scripts/run_server.py`：Windows policy + 自定义 uvicorn Selector loop factory 启动入口；
- [x] `requirements.txt`：三条新依赖单列；
- [x] `tests/conftest.py`：pytest 前切 Selector；
- [x] `tests/test_postgres_checkpointer.py`：8 条专项测试（4 M-9 + 4 G-9）；
- [x] `tests/test_thread_lock.py`：3 条（并发 confirm 一胜一 409 + 同库断言正反例）；
- [x] 全量 524 passed（2026-10-25）；
- [x] `database_url` / `postgres_conninfo` 同库启动断言（Day 17）。

未完成（明确不声称）：

- [x] 真实两进程 uvicorn 普通轮重启验证（2026-10-25，8 次调用，第二轮非 404）；
- [ ] HITL pending 的真实跨进程 `Command(resume)`（8 次预算已用满；桩测覆盖 pending 跨实例）；
- [ ] checkpoint TTL/归档/清理端点（G-8）；
- [x] confirm/cancel 并发串行化（Day 17，事务级 advisory lock；真机一 200 一 409）；
- [ ] chat 与 confirm 的并发串行化（G3-5，明确不声称）；
- [ ] exactly-once（G-5）；
- [ ] checkpoint 数据加密/访问控制/备份 runbook（M9-10）；
- [ ] 池饱和度与 PostgreSQL 连接数的 Prometheus 指标。

---

## 12. 涉及文件

实现：

- `app/core/checkpointer.py`
- `app/main.py`
- `app/api/deps.py`
- `app/core/config.py`
- `scripts/run_server.py`
- `tests/conftest.py`
- `tests/test_postgres_checkpointer.py`
- `requirements.txt`

文档：

- `docs/postgres-checkpointer-design.md`（本文）
- `README.md`（顶部现状、运行命令、API 404 语义、项目结构、测试、已知缺口、M-9 小节）
