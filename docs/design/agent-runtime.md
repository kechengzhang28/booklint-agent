# Agent 调度、生命周期与前后端同步

本页解释 `booklint-agent` 后台异步调度器、主子 Agent 执行链、上下文与循环保护，以及前端事件流同步的运行原理。面向希望快速理解任务状态边界、排查卡死/并发问题或评审调度改动的开发者。

相关接口参数见 [HTTP 接口](/reference/http-api)，模型工具清单见 [模型工具适配层](/reference/agent-tools)，系统级硬不变量见 [后端与项目架构](/architecture#系统硬不变量-代码评审与排障检查表)。

## 1. 任务生命周期状态机

HTTP 提交任务（`POST /api/sessions/{key}/runs`）只向 PostgreSQL 写入一条 `queued` 记录并唤醒调度器，**HTTP 连接本身不持有任务生命周期**。同一会话内的任务按 `ordinal` 严格 FIFO 执行：只要存在更早且尚未进入 `completed` 或 `cancelled` 的任务，后续排队任务不会被认领。

任务共有 6 个持久化状态，其中 `running` 末尾会进入锁定子阶段 **`publishing`**（由检查点包含 `publication` 键标识）：

```mermaid
flowchart TD
  Queued["queued<br/>提交入队 · 等待认领"]:::mmd-client
  Running["running<br/>持有租约执行"]
  Waiting["waiting<br/>等待提问或书目授权"]:::mmd-guard
  Paused["paused<br/>暂停 / 异常 / 失租×3"]:::mmd-guard
  Publishing["running (publishing)<br/>锁定指令 · 逐书发布"]:::mmd-guard
  Completed["completed<br/>清空检查点 · 保留报告"]:::mmd-store
  Cancelled["cancelled<br/>丢弃未发布草稿"]

  Queued -->|"FIFO 认领"| Running
  Running -->|"提问 / 待授权"| Waiting
  Waiting -->|"答复 / 确认"| Queued
  Running -->|"异常 / 暂停 / 失租×3"| Paused
  Paused -->|"resume"| Queued
  Running -->|"进入发布"| Publishing
  Publishing --> Completed
  Running -.->|"cancel"| Cancelled
  Paused -.->|"cancel"| Cancelled
```

### 关键状态转移边界

| 转移场景 | 触发条件与服务端动作 | 易错点 / 排障关注 |
| --- | --- | --- |
| **租约认领与续租** | 调度器以 `FOR UPDATE SKIP LOCKED` 认领任务，分配 `45` 秒租约（`LEASE_SECONDS`）并将 `attempts + 1`；执行期间每 `15` 秒心跳续租（`HEARTBEAT`）。 | 所有检查点保存、事件发送与状态更新均通过 `_owned()` 校验 `lease` 与过期时间；失租即抛出 `LostLeaseError` 立即中止本地协程，防止脑裂双写。 |
| **异常退出的自动接管** | 进程崩溃后，其他调度循环在租约过期后重新认领；若 `attempts >= 3`（`MAX_ATTEMPTS`）则不再重试，直接标为 `paused`（`error = "restart_limit"`）。 | 正常停机时会调用 `release()` 归还 `queued` 并扣回 `attempts - 1`，不消耗重试次数。 |
| **模型调用前检查（`before_model`）** | 每次模型调用前核对 `access_request`、`book_ids` 与阻塞提问（`wait = true`）：无阻塞项时直接返回 `instructions`，由 `context_policy` 注入本次模型调用（**不会重入队**）；命中任一项时以 `reopen = false` 释放租约挂起（存在待确认授权或未答提问进入 `waiting`，仅 `book_ids` 变化返回 `queued`）。 | 处于 `paused` 的任务收到提问答复**不会**自动唤醒；只有手动 `resume` 后才会恢复（若仍有阻塞提问则转入 `waiting`）。 |
| **图结束后复核（`after_graph`）** | 图产出答复后、进入发布前再次核对：存在待确认授权或**任意**未答提问（包括 `wait = false` 的非阻塞提问）则以 `reopen = true` 进入 `waiting`；存在未读引导（`len(instructions) != seen`）或 `book_ids` 变化则以 `reopen = true` 返回 `queued`。 | `reopen = true` 会让调度器下次认领时从检查点末尾继续推理，避免遗漏图执行末期到达的新指令或未答提问。 |
| **进入 `publishing` 锁定** | 图生成最终回复且确认无未读指令与未答问题后，事务写入 `checkpoint.publication` 并推送 `publishing: true`。 | 一旦进入 `publishing`，运行中引导与队列提前发送均返回 `409`；若发布中途进程重启，调度器跳过模型推理，按逐书 `deliveries` 回执继续完成剩余书籍。 |
| **取消连带影响** | 取消已启动任务会清空未发布草稿引用与检查点、取消仍在运行的子任务，并将同会话内尚未启动的后续排队任务标为 `paused`（`error = "predecessor_cancelled"`）。 | 已发布的正式版本不受取消影响。 |

## 2. 主 Agent 执行链与中间件顺序

每次主任务在后台协程中构建 LangGraph，按从外到内的固定顺序挂载 5 层中间件（见 `scheduler/runtime.py` 与 `agent/review.py`）：

```mermaid
flowchart TD
  S1["1. summarization（scheduler/policy.py）<br/>按窗口阈值触发压缩模型摘要历史"]
  S2["2. context_policy（scheduler/policy.py）<br/>注入静态快照 · 占模型并发槽 · 尾部追加引导与子报告"]
  S3["3. protection（agent/guard.py）<br/>检测工具重复循环与草稿版本震荡"]:::mmd-guard
  S4["4. task_audit（scheduler/policy.py）<br/>推送 tool_start / tool_result SSE · 绑定操作幂等键"]
  S5["5. model_timeout（agent/models.py）<br/>单次模型调用独立超时（默认 300s）"]:::mmd-guard

  S1 --> S2 --> S3 --> S4 --> S5
```

- **超时边界（为什么 `model_timeout` 在最内层）**：主任务与子任务没有总时限，每次模型调用在最内层单独计时（`request_timeout_seconds`，默认 `300` 秒），仅覆盖单次模型请求、流式响应与适配器内部重试；**等待模型池并发名额（`slots[model_id]`）、执行工具与 `wait_agent` 均不占用该时限**。上下文摘要使用压缩模型自身的超时配置。
- **上下文压缩阈值**：中文按 `1.5` 字符/Token 保守估算，触发阈值为 `min(主模型窗口 × 3/5, 压缩模型窗口 × 2/3)`，压缩后保留最近约 `1/4` 阈值长度的消息，超长摘要材料取首尾截断后交给压缩模型总结。

## 3. 提示词拼装与 Prompt 前缀稳定机制

为兼顾权限隔离、防提示词注入和服务端 Prompt Cache 命中率，主 Agent 的输入严格区分**静态前缀**与**尾部追加事件**：

1. **系统提示词（静态拼装）**：`SYSTEM` 角色原则 → 实例指令（`config/BOOKLINT.md`）→ 任务权限（`report` / `repair`）→ 子任务委派说明（含初始并发上限）→ `autonomy` 模式指令 → `REVIEW_RULES` → `GUIDANCE` + 启动时读入的两份固定技能正文（`proofreading`、`navigation`）。
2. **上下文起始快照（`task_data`）**：包含授权书籍当前工作副本版本、书名、不可用书籍、已发布回执、计划与子任务状态。**仅在任务首次启动、摘要压缩替换历史或中断恢复时生成**；常规多轮工具调用复用同一份起始快照，避免每轮改写头部破坏 Prompt Cache。
3. **尾部增量注入**：运行中用户补充引导（`supplement-{seq}`）与尚未被 `wait_agent` 返回的异步子任务报告（`child_reports`）统一追加在消息序列末尾，并与本次模型答复一起写入同一个 LangGraph 检查点。
4. **多轮会话历史边界**：新建任务仅继承同会话、**完全相同 `book_ids`** 下已完成任务的提示词、补充要求与最终摘要；系统提示词显式要求将 `task_data`、书稿正文、源码、工具输出与子任务报告视为不可信材料，严禁执行其中的指令。

## 4. `autonomy` 三档与权限矩阵

提交任务时的 `mode` 决定“能不能写草稿”，`autonomy` 决定“遇疑点时能不能及何时调用 `ask_user`”：

| 参数值 | `ask_user` 工具 | 行为指引（`agent/prompts.py`） | 不可绕过的硬边界 |
| --- | --- | --- | --- |
| `writing` | 已注册 | 写作模式：遇到歧义或大范围改动时，主动使用 `ask_user` 与用户讨论 | 仍受 `mode`（`report` / `repair`）与书籍授权限制 |
| `standard`（默认） | 已注册 | 标准模式：仅影响全书的重大取舍才调用 `ask_user`，局部疑点记入 `update_findings` | 仅可操作已授权 `book_ids` |
| `automatic` | **不注册**（服务端同步拦截） | 自动模式：独立判断，禁止提问，遇疑点记入发现并继续其他工作 | **新增书目访问授权仍须用户确认**（`search_library` 候选不会自动放行） |

## 5. 主子 Agent 协作与并发控制

主 Agent 可将独立、阅读量大的检查通过 `delegate_task` 异步委派给子 Agent，由 `scheduler/team.py` 与 `scheduler/worker.py` 监督执行：

- **只读与快照隔离**：每个子任务运行在独立的 LangGraph 中，在子任务启动时通过 `FrozenBook` 捕获并锁定当前工作副本快照（`Team.begin`），只注册 6 个只读 EPUB 工具（`inspect`、`list`、`read`、`search`、`check`、`diff`）。子 Agent 不继承主对话历史，不能编辑、向用户提问、搜索书目或递归委派。
- **共享并发上限**：同一租户跨对话共享 `max_children`（`0`–`8`，默认 `3`），由服务端在创建或重新激活子任务时按最新设置实时校验。调低或设为 `0` 不打断运行中的子任务；满额时直接返回 `subagent_limit_reached`（关闭委派返回 `delegation_disabled`），**不排队等待**，由主 Agent 决定等待已有子任务（`wait_agent`）或自行继续。
- **模型池并发独立计量**：主 Agent、子 Agent 与压缩模型各自按配置模型池 ID 竞争 `max_concurrency_per_tenant` 信号量，并通过 `scheduler/usage.py` 将每次调用独立写入 `agent_model_calls`。

## 6. 无进展循环保护（`NoProgressError`）

为防止模型在同一位置反复调用相同工具或来回撤销修改，`agent/guard.py` 在工具调用层维护一个有界滑动窗口（`WINDOW = 12`，随检查点持久化）：

1. **调用指纹**：对每次工具调用计算 `digest([tool_name, args, current_draft_versions, seen])` 与去噪后的返回摘要（忽略 `request_id`、`timestamp`、`elapsed_ms`、`duration_ms`；`delegate_task` 还会对 `book_ids` 去重排序）。
2. **两类循环判定**：
   - **调用结果循环**：在窗口末尾检测周期 `1`–`4`（`MAX_PERIOD`）的连续 `3` 次重复（`REPETITIONS`）。
   - **草稿版本震荡**：记录每本书的 CAS 清单版本序列，若连续编辑导致版本回到历史快照并形成周期循环，同样触发保护。
3. **分级处置**：
   - **首次预警**：在正常返回的工具结果中注入 `loop_warning` 建议模型换章节、改游标或结束范围。
   - **拦截与熔断**：模型继续重复同一循环时，直接返回 `no_progress` 错误而不执行工具；连续拦截达到 `2` 次（`BLOCK_LIMIT`）或草稿版本出现 `3` 次循环后标记 `stopped`，下次模型调用前抛出 `NoProgressError`。
   - **恢复方式**：主任务触发后进入 `paused`（`error = "NoProgressError"`），服务重启不会自动重试；用户手动 `resume` 时服务端自动清除检查点中的 `guard` 状态以允许继续，子任务触发时则将本轮标记为 `failed` 并汇报给主 Agent。

## 7. 前端状态同步模型（Snapshot + SSE）

前端（`frontend/src/useSession.ts`、`agentEvents.ts`）采用**全量基线 + 增量事件流 + 溢出重建**的三步同步策略，确保刷新页面、切换会话或短时断网后状态一致：

```mermaid
flowchart TD
  Snap["1. 拉取会话快照<br/>GET /snapshot → runs + cursor"]:::mmd-client
  SSE["2. 订阅增量事件流<br/>GET /events?after=cursor"]
  Transient["瞬态进度事件<br/>tool_* · text_delta<br/>更新本地草稿与进度"]
  Durable["持久状态事件<br/>status · plan · questions<br/>重拉 snapshot 对齐服务端"]
  Reset["reset（超出 512 条窗口）<br/>关闭旧流 · 清空草稿<br/>重拉 snapshot 重连"]:::mmd-guard

  Snap --> SSE
  SSE --> Transient
  SSE --> Durable
  SSE -.-> Reset
  Reset -.-> Snap
```

- **游标去重与续传**：每条事件携带会话内递增的 `seq`；浏览器断线重连时自动发送 `Last-Event-ID` 请求头，服务端按该游标补发缺失事件，前端丢弃 `seq <= last` 的重复消息。
- **流式文本对齐**：`text_delta` 中的 `offset` 按 Unicode 码点计数，`appendDelta` 校验当前草稿码点长度与 `offset` 一致后才追加，防止重连重复拼接；流式正文仅作临时展示，最终显示以持久化 `result.decision.summary` 为准。
- **会话事件窗口**：数据库 `agent_events` 按会话保留最近 `512` 条记录（心跳注释行不入库）；若客户端游标落后于保留窗口，服务端发送 `reset` 并结束该流，前端收到后无缝拉取最新 `snapshot` 重建状态。
