# 后端与项目架构

本文描述当前仓库**已实现**的模块结构、核心调用链与权限边界。

## Harness 设计原则

Harness 包括提示词、工具、运行状态、权限、调度和验证。评审改动时遵循以下原则。

1. **最小必要机制**。先说明观察到的失败，以及现有工具无法解决它的原因。
2. **模型自主决策**。让主 Agent 选择步骤、分工和复核方式。独立、阅读量大的任务适合考虑并行。避免按章节数强制委派或要求用满并发。
3. **明确执行边界**。服务端负责租户隔离、授权、版本一致性、原子写入、资源上限和发布校验。
4. **提供事实**。区分实际读取、模型判断、格式检查和发布结果，各自保留证据。
5. **渐进增加复杂度**。先改善信息和工具说明，再根据实际失败评估额外流程。
6. **保持可移除性**。补偿模型弱点的策略应能单独替换或删除，模型升级后重新评估。
7. **实验驱动**。固定样本、模型、权限和预算，逐项对比。先看漏修、误修与交付可靠性，再看耗时和用量。分别记录主模型、子任务和摘要调用，不以委派次数衡量成功。

## 请求与数据流概览

```text
  浏览器 / 客户端
    ├── 产品首页 (/) ──────────▶ sessions.py (/api/sessions/*)
    │                            ├── 创建会话、提交/引导/控制任务、SSE 事件流 (/events)
    │                            └── scheduler/runtime.py (后台 LangGraph 调度)
    │                                  ├── agent/models.py        (模型池与限流)
    │                                  ├── agent/context.py       (任务状态与原生摘要封装)
    │                                  ├── agent/guard.py         (无进展循环保护)
    │                                  ├── scheduler/task_tools.py (计划 / 提问)
    │                                  ├── scheduler/team.py + worker.py (子 Agent 调查)
    │                                  ├── scheduler/report.py    (覆盖统计与交付打包)
    │                                  ├── scheduler/usage.py     (agent_model_calls 采集)
    │                                  └── tools/agent.py         (6 只读 + 5 预览白名单)
    │
    ├── 书架与批量操作 ────────▶ shelf.py (/api/books/cover、/export、/delete)
    │
    ├── 持久化书库 ────────────▶ library.py (/api/books/*)
    │                            ├── GET 单书 ──▶ inspect（元数据及统计）
    │                            ├── /compare ──▶ diff（版本比较）
    │                            └── /download     ──▶ 原书直出 / 修订版经 EPUBCheck 守卫
    │
    └── 独立校验 ────────────▶ app.py (/api/epub/validate) ──▶ validation.validated
```

独立的实验框架 `evaluation/` 通过 HTTP API 驱动产品：每轮使用独立 Compose 项目，每次运行使用不同租户的应用进程。生产镜像不安装实验包。

## 目录概览

```text
booklint-agent/
├── backend/
│   ├── pyproject.toml           # 依赖与 Ruff 规则配置
│   ├── smoke.py                 # 冒烟测试（首页、JS 资源、健康检查）
│   ├── src/booklint/
│   │   ├── app.py               # FastAPI 入口、路由挂载、流式收包（64 MiB）与异常映射
│   │   ├── library.py           # 书库列表、导入、单书、版本与下载路由
│   │   ├── shelf.py             # 封面读取、批量导出与事务性批量删除路由
│   │   ├── sessions.py          # 会话、任务、引导、SSE 事件流、多书引用与用量路由
│   │   ├── migrate.py           # 一次性 SQL 迁移（v1–v10）与受限角色授权
│   │   ├── patch.py             # 原版坐标批量补丁引擎与全书回读校验
│   │   ├── validation.py        # EPUBCheck 子进程封装与导出守卫
│   │   ├── workspace.py         # BookWorkspace 工作副本服务（协调存储与补丁）
│   │   ├── agent/               # 模型接入与主子 Agent 共用能力
│   │   │   ├── chatgpt.py       # ChatGPT 订阅流式 Responses API 适配
│   │   │   ├── chatgpt_auth.py  # 本地单用户 ChatGPT OAuth 授权与令牌刷新
│   │   │   ├── models.py        # settings.toml 解析、模型池与单次调用时限（request_timeout_seconds）
│   │   │   ├── context.py       # 任务状态与 LangChain 原生摘要消息封装
│   │   │   ├── guard.py         # 重复调用检测与 NoProgressError 循环保护
│   │   │   ├── local_trace.py   # 实验追踪采集（按 BOOKLINT_EVAL_CAPTURE 控制）
│   │   │   ├── probe.py         # 独立模型工具调用探针（不参与任务计量）
│   │   │   ├── prompts.py       # 主子角色、交付约定与自主模式指令
│   │   │   ├── review.py        # 校对循环状态、Decision / Outcome 模型
│   │   │   └── skills/          # 内置技能正文（navigation、proofreading）
│   │   ├── scheduler/           # 后台持久化调度与多 Agent 编排
│   │   │   ├── runtime.py       # 独立进程内调度循环与租约接管
│   │   │   ├── sessions.py      # 会话历史与 FIFO 任务认领
│   │   │   ├── checkpoint.py    # LangGraph 步骤检查点
│   │   │   ├── inbox.py         # 运行中引导、提问挂起/唤醒与 SSE 事件日志
│   │   │   ├── policy.py        # 单次任务的上下文与自主模式策略
│   │   │   ├── task_tools.py    # 计划与 ask_user 工具
│   │   │   ├── scope.py         # 书目搜索与用户确认引用授权
│   │   │   ├── team.py          # 子任务监督器与并发控制
│   │   │   ├── worker.py        # 冻结快照的只读子 Agent LangGraph
│   │   │   ├── management.py    # delegate_task、send_message、wait_agent、cancel_task
│   │   │   ├── ledger.py        # 父任务租约围栏与子任务账本
│   │   │   ├── drafts.py     # 基于版本基线的私有草稿
│   │   │   ├── access.py        # 按任务逐书汇总跨快照访问
│   │   │   ├── findings.py      # 存疑与未完成事项
│   │   │   ├── report.py        # 逐书发布、Markdown 报告与 ZIP 交付打包
│   │   │   ├── stream.py        # 主 Agent 的 Markdown 正文增量
│   │   │   └── usage.py         # agent_model_calls 逐次调用持久化与汇总
│   │   ├── epub/                # 安全读取与操作内核
│   │   │   ├── snapshot.py      # 文件清单、内存预览和按需打包
│   │   │   ├── container.py     # 大小/条目限制、open_container、resolve、parse
│   │   │   ├── xhtml.py         # 块边界与内联文本 Run 提取
│   │   │   ├── deletion.py      # 受保护路径与删除后的引用检查
│   │   │   ├── relocate.py      # XML/CSS 引用解析与移动后的相对路径计算
│   │   │   ├── navigation.py    # XHTML 导航与 NCX 目标验证
│   │   │   ├── source.py        # 文本扩展名与源码大小上限常量
│   │   │   └── inspector.py     # manifest、资源统计与 spine 解析
│   │   ├── tools/               # 工具注册表与适配层
│   │   │   ├── __init__.py      # TOOLS 注册表与 run_tool
│   │   │   ├── common.py        # ToolError 与共享源码读取辅助
│   │   │   ├── inspect.py       # inspect 工具
│   │   │   ├── catalog.py       # list 工具
│   │   │   ├── read.py          # read 工具
│   │   │   ├── search.py        # search 工具
│   │   │   ├── check.py         # check 工具（EPUBCheck 只读诊断）
│   │   │   ├── comparison.py    # diff 工具（all / resource / paragraph / patch / source）
│   │   │   ├── revisions.py     # BookContext、edit 预览与独立 commit_edits
│   │   │   ├── anchors.py       # 原文锚点解析与 Batch 构建
│   │   │   └── agent.py         # 模型工具白名单、Schema 和结构化错误
│   │   └── storage/             # 持久化层与 SQL 迁移
│   │       ├── cas.py           # 每租户独立的 disk-objectstore
│   │       ├── files.py         # 按租户隔离的内容寻址文件存储
│   │       ├── postgres.py      # psycopg 仓储与乐观锁版本更新
│   │       ├── schema.sql       # v1：books / book_versions 与 RLS
│   │       ├── sessions.sql     # v3：agent_sessions / agent_runs
│   │       ├── context.sql      # v4：book_notes / note_operations（历史遗留表，当前 Agent 不再读写）
│   │       ├── interaction.sql  # v5：agent_events 与运行中交互字段
│   │       ├── delegation.sql   # v6：agent_limits / child_checkpoints
│   │       ├── scope.sql        # v7：多书引用与书目元数据字段
│   │       └── usage.sql        # v9：agent_model_calls 逐次调用用量
│   └── tests/                   # 单元测试、PostgreSQL 验收与 Docker 端到端测试
├── evaluation/                  # 独立实验包（booklint_eval）、套件与测试
└── frontend/
    ├── biome.json               # Biome 检查与格式配置
    └── src/
        ├── Product.tsx          # 产品首页与新对话发起
        ├── AgentPanel.tsx       # Agent 对话面板、子任务状态与报告交付
        ├── Composer.tsx         # 输入框、上传、@ 引用与模式切换
        ├── AgentBooks.tsx       # 对话内引用书籍选择器
        ├── Shelf.tsx            # 书籍管理（列表/书架、批量操作与版本恢复）
        ├── History.tsx          # 侧栏会话搜索、置顶、重命名与删除
        ├── PersonalSettings.tsx # 外观、快捷键、模型选择、子任务并发上限与自定义指令
        ├── Usage.tsx            # Token 用量汇总页
        ├── useSession.ts        # 会话快照与 SSE 事件流断线重连
        ├── preferences.ts       # 浏览器本地偏好与草稿暂存
        └── agentEvents.ts       # SSE 事件归并逻辑
```

## 核心调用关系

- **后台调度与交付**：`sessions.py` 写入 `agent_sessions` 与 `agent_runs` 后唤醒 `scheduler/runtime.py`。调度器按租户和模型限制并发与单次调用时限（`request_timeout_seconds`，默认 `300` 秒，无任务总时限），使用 LangChain 原生摘要压缩历史，并持久化检查点和 SSE 事件（`agent_events`）；异常退出在租约到期后接管，连续三次过期或执行报错则暂停。
- **主子 Agent 协作**。子任务只读委派时的快照，返回检查范围、位置、证据和疑点。主 Agent 在当前工作副本核实并独立决定修改。
- **任务报告**。主 Agent 直接流式输出 Markdown。`scheduler/findings.py` 保存需要判断的问题，`scheduler/access.py` 逐书汇总本次任务的跨版本访问，`scheduler/report.py` 结合校验和发布结果生成报告。Agent 自行判断是否补查。
- **模型上下文**：主 Agent 在任务启动、压缩或恢复时生成书籍版本、计划、未解决发现和子任务状态的快照。正常调用复用该快照，后续变化从工具调用及结果获取。异步子任务报告和补充要求追加到历史末尾，与模型答复一起写入检查点。已由 `wait_agent` 返回的报告不重复注入。服务端仍按实时权限和工作副本版本校验写入。
- **用量追踪**：`scheduler/usage.py` 将每次主 Agent、子 Agent 与压缩模型的调用写入 `agent_model_calls`，独立于检查点和最终报告，中断任务也能保留已知 Token。
- **持久化书库与批量操作**：`BookWorkspace` 组合 `FileStore`、`ObjectStore`、`PostgresBookRepository` 和 `apply_batch`；`shelf.py` 负责封面读取、批量 ZIP 导出及在锁保护下校验活动任务占用后的事务性删除。
- **独立校验**：实验框架通过 `/api/epub/validate` 对上传内容执行 EPUBCheck，不写入书库。

## 文件级工作版本设计

- **原书保留**：原书按上传字节完整保存；每次导入同时将 ZIP 条目写入租户独立的 `disk-objectstore`。
- **清单快照**：工作空间、工具与编辑内核统一使用 `Snapshot`。仅在导入、原书归档、校验与下载等边界处理 EPUB 整包。PostgreSQL 的 `book_versions.manifest` 使用 JSONB 数组记录路径、对象摘要、未压缩长度和压缩方式（数组顺序即条目顺序）。版本与清单内容绑定，恢复只切换当前指针。
- **按需打包**：工具直接读取快照，预览仅在内存中叠加变更，提交只写入变化对象。原书校验使用原始 ZIP，工作版本仅在执行 `check` 或下载时才打包；资源差异直接对比清单中的摘要。
- **容错导入**：书库先校验 ZIP 安全性（要求至少含合法 `mimetype`、`META-INF/container.xml` 或 `.opf` 之一）。包结构解析失败时以 `container_only` 状态入库并按路径诊断；独立接口 `/api/epub/validate` 仍严格解析。
- **五类受控修改**：
  - 正文补丁：仅处理可定位的 UTF-8 正文，拒绝签名、加密与不安全跨标签修改。
  - 源码补丁：按路径和行列定位单行替换，与正文补丁复用同一套版本检查、预览与提交入口，改后回读并验证包结构。
  - 新增文件（`create`）：在内存清单中与源码替换合并验证，确认后才持久化。
  - 移动文件（`move`）：同一清单中更新路径与 XML/CSS 引用，内容未变的文件复用原对象。
  - 删除文件（`delete`）：仅从候选清单移除路径，提交前检查保留文档和阅读顺序，不清除共享对象。

::: info 后续计划
对象压实与无引用对象自动回收尚未在生产中启用；目前仅在隔离测试库验证了离线回收流程。
:::

## 编辑工具与写入边界

- **任务工作副本**。每个任务按书保存基准版本和最新 CAS 清单。PostgreSQL 在同一事务中登记清单与操作回执。重启后按清单加载，重放已完成操作不重复写入。追加指令保留已写入的草稿，过期决策不能继续写入。取消清除未发布草稿引用。
- **预览与提交分离**。内部工具 `edit` 只生成预览，调度器按权限与版本检查发布修改。HTTP 不提供直接提交补丁的入口。
- **模型侧隔离**。主 Agent 的 `edit_*` 只推进工作副本，子 Agent 仅读取冻结快照。最终发布前锁定指令序号，发布期间仅允许排队。运行时检查每本书的净变化、权限、校验结果和基准版本，重启后按逐书回执继续，无需再次推理。
- **多书授权隔离**：`search_library` 只返回书目元数据；新增内容访问必须经用户通过 `POST /api/sessions/runs/{run}/references/{token}` 确认（即使 `automatic` 模式也不例外）。
- **身份边界**：租户由服务端依赖提供，HTTP 参数与请求头不能切换租户；当前免登录实例仅限本机，未实现账号登录体系。
