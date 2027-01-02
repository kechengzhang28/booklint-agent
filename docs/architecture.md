# 后端与项目架构

本页提供 `booklint-agent` 的全局心智地图：子系统职责、核心数据流、**不可破坏的系统不变量**，以及按开发/排障任务划分的代码寻路入口。

## 系统鸟瞰与请求数据流

应用由单个 FastAPI 进程承载前端静态资源、HTTP API 与后台异步调度器，配合 PostgreSQL 17（RLS 租户隔离）、租户级 CAS 对象存储与 EPUBCheck 子进程运行。独立评测包 `evaluation/` 仅通过黑盒 HTTP API 驱动隔离 Compose 实例，生产镜像不安装评测依赖。

```mermaid
flowchart TB
  Client["浏览器前端 (React 19 / Vite)"]
  Eval["独立评测框架 (evaluation/booklint_eval)"]

  subgraph App["FastAPI 单进程 (backend/src/booklint)"]
    HTTP["HTTP 接入层<br/>app.py · library.py · shelf.py · sessions.py"]
    Sched["后台调度与多 Agent<br/>scheduler/* · agent/*"]
    Kernel["EPUB 内核与工具层<br/>epub/* · tools/* · patch.py"]
    Workspace["工作区与校验守卫<br/>workspace.py · validation.py"]
  end

  subgraph Infra["持久化与外部依赖"]
    PG[("PostgreSQL 17 + RLS<br/>元数据 · 会话 · 检查点 · 事件 · 用量")]
    CAS[("租户文件与 CAS 对象库<br/>/data/tenants/{tenant}")]
    LLM["模型池<br/>OpenAI / ChatGPT / Anthropic /<br/>Google / DeepSeek / Ollama"]
    EPUBCheck["EPUBCheck JVM 子进程"]
  end

  Client -->|"HTTP + SSE (/api/sessions/*, /api/books/*)"| HTTP
  Eval -->|"黑盒 HTTP API (/api/books, /api/sessions, /api/epub/validate)"| HTTP

  HTTP -->|"写入任务并唤醒 / 读取快照与事件"| Sched
  HTTP -->|"导入 · 详情 · 比较 · 恢复 · 下载 · 批量操作"| Workspace
  HTTP -->|"独立校验 (/api/epub/validate)"| EPUBCheck

  Sched -->|"只读工具 + edit_* 私有草稿"| Kernel
  Sched -->|"按角色调用与并发限流"| LLM
  Sched -->|"逐书复检与原子发布"| Workspace

  Kernel --> Workspace
  Workspace --> PG
  Workspace --> CAS
  Workspace -->|"按需打包校验"| EPUBCheck
  Sched --> PG
  Sched -->|"持久化任务草稿清单"| CAS
```

## 子系统职责与依赖边界

为避免文档随小文件重构过时，这里按粗粒度子系统界定职责与**禁止越界的依赖方向**：

| 子系统 | 代码位置 | 拥有什么概念 | 严格边界（禁止事项） |
| --- | --- | --- | --- |
| **HTTP 接入层** | `backend/src/booklint/app.py`、`library.py`、`shelf.py`、`sessions.py` | 路由、参数校验、64 MiB 流式收包、租户依赖注入、SSE 事件推送与错误码映射 | 不持有长任务生命周期；不暴露直接提交补丁的 HTTP 接口；不接受客户端参数切换租户 |
| **后台调度与编排** | `backend/src/booklint/scheduler/` | 独立异步调度循环、租约心跳、LangGraph 检查点、运行中引导与提问挂起、子任务监督、私有草稿账本、逐书发布与用量采集 | 主任务与子任务状态必须经数据库持久化，不能依赖内存状态存活；发布阶段禁止接受新引导 |
| **模型接入与 Agent 核心** | `backend/src/booklint/agent/` | 模型池配置（`settings.toml`）、ChatGPT OAuth 订阅适配、系统提示词与内置技能（`SKILL.md`）、上下文摘要封装、无进展循环保护、实验追踪与探针 | 不直接触碰正式书库写入；`probe.py` 绝不打开真实书库或计入业务用量 |
| **EPUB 内核与工具层** | `backend/src/booklint/epub/`、`tools/`、`patch.py` | `Snapshot` 文件清单、安全容器解析、XHTML 段落/Run 抽取、源码定位、5 类受控编辑与引用重写、原文锚点解析、7 个内部工具与模型白名单 | 统一操作内存 `Snapshot`，不直接感知 HTTP 或调度状态；`tools/agent.py` 白名单绝不直接写书库 |
| **工作区与持久化** | `backend/src/booklint/workspace.py`、`validation.py`、`migrate.py`、`storage/` | 原书归档、每租户 `disk-objectstore` CAS、PostgreSQL 仓储与乐观锁、SQL 迁移（v1–v10）与受限角色授权、EPUBCheck 缓存与导出守卫 | 应用连接必须使用受限非超级用户角色并启用事务级 RLS；禁止向应用进程传入迁移凭据 |
| **前端界面** | `frontend/src/` | 书库管理、多书会话、SSE 增量归并与断线重建、子任务进度、报告与交付包下载、个人偏好与用量视图 | 构建产物输出到 `backend/src/booklint/static/`，禁止手动修改生成目录；前端权限提示不能替代服务端校验 |
| **独立评测框架** | `evaluation/` | 通过 HTTP API 驱动隔离 Compose 环境运行 `smoke` / `full` / `benchmark` 套件、记录运行追踪与复跑 | 与生产镜像隔离；不直接访问生产库或绕过产品接口修改书库 |

## 系统硬不变量（代码评审与排障检查表）

评审改动（尤其是涉及并发、权限、状态机或模型交互的 PR）时，优先核对下表中的系统红线：

| 不变量 | 强制守卫位置 | 被破坏会引发什么事故 | 改动相关区域时必查 |
| --- | --- | --- | --- |
| **1. 租户隔离由服务端与 RLS 双重锁定** | `library.py`、`storage/postgres.py`、`migrate.py` | 越权读取/修改他租户书籍、会话或 CAS 对象 | 任何新增 SQL 表、连接池查询或 HTTP 路由；应用角色严禁 `SUPERUSER`/`BYPASSRLS` |
| **2. 删书与提交任务遵守同一锁顺序** | `shelf.py`、`scheduler/sessions.py` | 并发删书与提交任务发生 PostgreSQL 死锁，或运行中任务丢失所引用书籍 | 必须先锁 `agent_sessions` 再锁 `books`；存在未结束任务引用时拒绝删书（`409`） |
| **3. 写入权限三层隔离** | `tools/agent.py`、`agent/review.py`、`scheduler/drafts.py`、`scheduler/report.py` | 模型越权直接修改正式书库，或在仅检查模式下落盘修改 | 底层白名单只做内存预览（`preview_*`），主 Agent 修复模式转为草稿写入（`edit_*`），最终发布由宿主复检执行 |
| **4. 子 Agent 绝对只读且隔离上下文** | `scheduler/worker.py`、`scheduler/drafts.py`（`FrozenBook`） | 子任务并发写爆草稿、递归委派失控或私自向用户提问 | 子 Agent 仅能读取委派时的冻结快照，仅注册 6 个只读工具，不继承主对话历史 |
| **5. 草稿写入校验前提与操作幂等** | `scheduler/drafts.py`、`scheduler/ledger.py` | 过期决策继续覆盖新草稿、重启重放重复修改、或存在未答提问时偷跑写入 | 写入事务必须校验 `mode == "repair"`、`expected_version`、基准 `library_version`、`seen`、非 `publishing` 且无待答问题/授权，并查 `ops` 幂等回执 |
| **6. 发布阶段锁定且支持按回执续传** | `scheduler/inbox.py`、`scheduler/report.py`、`scheduler/runtime.py` | 发布中途被新引导打断导致部分书籍重复发布或报告失真 | 进入 `publishing` 后拒绝直接引导与队列提前发送（`409`）；中断重启后跳过已有逐书回执的书籍，不重新推理 |
| **7. 修订版导出与发布必过 EPUBCheck 门禁** | `validation.py`、`workspace.py` | 损坏 EPUB 或新增合规警告的修订版流出 | 修订版发布/下载要求无 `FATAL`/`ERROR`、相对原书无新增 `WARNING`，发布时不得重引入父版本已消除的 `WARNING`；原书按上传字节直出 |
| **8. 多书内容访问须用户显式授权** | `scheduler/scope.py`、`sessions.py` | Agent 通过 `search_library` 自行读取未授权书籍正文 | `search_library` 仅返书目元数据；扩大 `book_ids` 必须经用户确认（`automatic` 模式也不例外） |
| **9. Prompt 静态前缀稳定与尾部追加** | `scheduler/policy.py`、`agent/context.py` | Prompt Cache 频繁失效、上下文膨胀或恢复后丢失运行中引导 | 仅在任务启动、摘要压缩或恢复时生成任务快照；异步子报告和用户引导追加至消息末尾并同检查点持久化 |
| **10. 容器解析与资源硬上限** | `epub/container.py`、`epub/source.py`、`app.py` | ZIP 炸弹、XXE/实体膨胀或内存溢出拖垮进程 | 上传 `64 MiB`、条目 `10000`、解压 `256 MiB`、单 XML `8 MiB`、XML 总预算 `32 MiB`；拒绝加密、签名修改与自定义 XML 实体 |

## 按任务代码寻路表

需要修改某类行为或排查对应故障时，按以下入口定位（通常只需看 2–4 个文件）：

| 你想做的事 / 排查的问题 | 首选入口文件 |
| --- | --- |
| 新增或调整 EPUB 只读/编辑工具 | `backend/src/booklint/tools/` → `tools/agent.py`（白名单）→ `agent/review.py`（主 Agent 映射） |
| 调整主/子 Agent 提示词、内置技能或校对策略 | `backend/src/booklint/agent/prompts.py`、`agent/skills/*/SKILL.md`、`scheduler/policy.py` |
| 排查任务卡死、租约过期、暂停/取消或子任务并发问题 | `backend/src/booklint/scheduler/runtime.py`、`scheduler/sessions.py`、`scheduler/team.py`、`scheduler/inbox.py` |
| 排查正文/源码补丁定位失败、冲突或发布被拒 | `backend/src/booklint/tools/anchors.py`、`patch.py`、`scheduler/drafts.py`、`validation.py` |
| 新增模型供应商或调整模型池/超时配置 | `backend/src/booklint/agent/models.py`、`agent/chatgpt.py`、`agent/chatgpt_auth.py`、`agent/probe.py` |
| 修改数据库结构、迁移或 RLS 权限 | `backend/src/booklint/migrate.py`、`storage/*.sql`、`storage/postgres.py` |
| 排查前端对话状态不同步、SSE 断线或报告展示 | `frontend/src/useSession.ts`、`frontend/src/agentEvents.ts`、`frontend/src/AgentPanel.tsx`、`backend/src/booklint/sessions.py` |
| 调整书库导入、封面、批量导出或删书校验 | `backend/src/booklint/library.py`、`shelf.py`、`workspace.py` |

## 核心写入与发布隔离模型

一次修复任务的修改必须依次穿过三层边界，模型永远没有直接提交正式版本的工具：

```mermaid
flowchart LR
  LLM["主 Agent (修复模式)"] -->|"edit_text / edit_source /<br/>edit_create / edit_move / edit_delete"| Preview["1. 内存预览层<br/>tools/agent.py + anchors.py<br/>解析原文锚点 · 校验结构与冲突"]
  Preview -->|"ResolvedPreview"| Draft["2. 任务私有草稿层<br/>scheduler/drafts.py + ledger.py<br/>校验版本/seen/提问 · 写 CAS 清单与 ops 回执"]
  Draft -->|"任务结束锁定 publishing"| Publish["3. 宿主发布层<br/>scheduler/report.py + validation.py<br/>逐书净变化检查 · EPUBCheck 门禁 · 乐观锁落盘"]
  Publish -->|"每书至多 +1 版本"| BookDB[("正式书库版本<br/>books + book_versions")]
```

- **后台调度与恢复**：`sessions.py` 写入 `agent_sessions` 与 `agent_runs` 后唤醒 `scheduler/runtime.py`。调度器按租户和模型池限制并发与单次调用时限（`request_timeout_seconds`，默认 `300` 秒，无任务总时限），用 LangChain 原生摘要压缩历史并持久化检查点与 SSE 事件（`agent_events`）；异常退出在租约到期后由调度器接管，连续三次过期或执行报错则暂停。
- **主子协作与报告**：子任务仅读取冻结快照并返回范围、位置、证据与疑点；主 Agent 在当前工作副本核实并决定修改。`scheduler/findings.py` 维护存疑与未完成项，`scheduler/access.py` 跨版本汇总访问证据，`scheduler/report.py` 结合校验与发布结果生成最终报告与交付 ZIP。
- **用量追踪**：`scheduler/usage.py` 将每次主 Agent、子 Agent 与压缩模型的调用独立写入 `agent_model_calls`，中断任务也能保留已知 Token 记录。

## 文件级工作版本与受控修改

- **原书保留与清单快照**：导入时原书按原始字节完整归档，同时将 ZIP 条目写入租户独立的 `disk-objectstore`。工作区、工具与编辑内核统一面向 `Snapshot`（PostgreSQL `book_versions.manifest` 用有序 JSONB 数组记录路径、对象摘要、未压缩长度和压缩方式）。版本与清单内容绑定，恢复旧版只切换当前指针。
- **按需打包**：预览仅在内存中叠加变更，提交只写入变化对象；原书校验使用原始 ZIP，工作版本仅在执行 `check` 或导出/下载时才打包；资源差异直接对比清单摘要。
- **容错导入**：书库先校验 ZIP 安全并要求至少含合法 `mimetype`、`META-INF/container.xml` 或 `.opf` 之一；包结构损坏时以 `container_only` 入库供源码诊断，而独立接口 `/api/epub/validate` 仍严格解析。
- **五类受控修改**：
  - **正文补丁**：仅处理可定位的 UTF-8 正文，拒绝签名、加密与不安全跨标签修改。
  - **源码补丁**：按路径和行列单行替换，复用同一套版本检查、预览与提交入口，改后回读并验证包结构。
  - **新增文件（`create`）**：在内存清单中与源码替换合并验证，确认后持久化。
  - **移动文件（`move`）**：同一清单中更新路径并重写 XML/CSS 引用，未变内容复用原对象。
  - **删除文件（`delete`）**：从候选清单移除路径，提交前检查保留文档引用与阅读顺序，不清除共享对象。

::: info 后续计划
对象压实与无引用对象自动回收尚未在生产中启用；目前仅在隔离测试库验证了离线回收流程。
:::

## Harness 设计原则

Harness 包括提示词、工具、运行状态、权限、调度和验证。评审改动时遵循以下原则。

1. **最小必要机制**。先说明观察到的失败，以及现有工具无法解决它的原因。
2. **模型自主决策**。让主 Agent 选择步骤、分工和复核方式。独立、阅读量大的任务适合考虑并行。避免按章节数强制委派或要求用满并发。
3. **明确执行边界**。服务端负责租户隔离、授权、版本一致性、原子写入、资源上限和发布校验。
4. **提供事实**。区分实际读取、模型判断、格式检查和发布结果，各自保留证据。
5. **渐进增加复杂度**。先改善信息和工具说明，再根据实际失败评估额外流程。
6. **保持可移除性**。补偿模型弱点的策略应能单独替换或删除，模型升级后重新评估。
7. **实验驱动**。固定样本、模型、权限和预算，逐项对比。先看漏修、误修与交付可靠性，再看耗时和用量。分别记录主模型、子任务和摘要调用，不以委派次数衡量成功。
