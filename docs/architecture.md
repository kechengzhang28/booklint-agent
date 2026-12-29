# 后端与项目架构

本文描述当前仓库**已实现**的模块结构、核心调用链与权限边界。

## 请求与数据流概览

```text
  浏览器 / 客户端
    ├── 产品首页 (/) ──────────▶ sessions.py (/api/sessions/*)
    │                            ├── 创建会话、提交/引导/控制任务、SSE 事件流 (/events)
    │                            └── scheduler/runtime.py (后台 LangGraph 调度)
    │                                  ├── agent/models.py        (模型池与限流)
    │                                  ├── agent/context.py       (上下文裁剪与增量摘要)
    │                                  ├── agent/guard.py         (无进展循环保护)
    │                                  ├── scheduler/task_tools.py (计划 / 便签 / 技能 / 提问 / 证据)
    │                                  ├── scheduler/team.py + worker.py (子 Agent 与提案)
    │                                  ├── scheduler/report.py    (覆盖统计与交付打包)
    │                                  ├── scheduler/usage.py     (agent_model_calls 采集)
    │                                  └── tools/agent.py         (6 只读 + 5 预览白名单)
    │
    ├── 书架与批量操作 ────────▶ shelf.py (/api/books/cover、/export、/delete)
    │
    ├── 持久化书库 ────────────▶ library.py (/api/books/*)
    │                            ├── /tools/{name} ──▶ BookContext ──▶ tools.run_tool (含 edit 预览 / diff)
    │                            ├── /preview      ──▶ revisions.edit (内存预览，不写入)
    │                            ├── /patches      ──▶ revisions.commit_edits ──▶ BookWorkspace.commit_batch
    │                            └── /download     ──▶ 原书直出 / 修订版经 EPUBCheck 守卫
    │
    ├── 临时工具 (/dev) ───────▶ app.py (/api/dev/tools/*)
    │                            └── tools.run_tool (inspect / list / read / search / check)
    │
    └── 临时预览 (/dev) ───────▶ app.py (/api/epub/*)
                                 ├── inspect ──▶ epub.inspect_book (严格解析)
                                 └── validate / revise ──▶ patch.apply_patch + validation.validated (EPUBCheck)
```

独立的实验框架 `evaluation/` 通过 HTTP 或浏览器驱动产品：每轮使用独立 Compose 项目，每次运行使用不同租户的应用进程。生产镜像不安装实验包。

## 目录概览

```text
booklint-agent/
├── backend/
│   ├── pyproject.toml           # 依赖与 Ruff 规则配置
│   ├── smoke.py                 # 冒烟测试（首页、JS 资源、健康检查）
│   ├── src/booklint/
│   │   ├── app.py               # FastAPI 入口、路由挂载、流式收包（64 MiB）与异常映射
│   │   ├── library.py           # 书库列表、导入、单书、版本、补丁与下载路由
│   │   ├── shelf.py             # 封面读取、批量导出与事务性批量删除路由
│   │   ├── sessions.py          # 会话、任务、引导、SSE 事件流、多书引用与用量路由
│   │   ├── migrate.py           # 一次性 SQL 迁移（v1–v9）与受限角色授权
│   │   ├── patch.py             # 原版坐标批量补丁引擎与全书回读校验
│   │   ├── validation.py        # EPUBCheck 子进程封装与导出守卫
│   │   ├── workspace.py         # BookWorkspace 工作副本服务（协调存储与补丁）
│   │   ├── agent/               # 模型接入与单书 Agent 基础能力
│   │   │   ├── models.py        # settings.toml 解析、模型池与供应商适配器
│   │   │   ├── context.py       # Token 预算估算、证据引用分页与增量摘要
│   │   │   ├── guard.py         # 重复调用检测与 NoProgressError 循环保护
│   │   │   ├── local_trace.py   # 实验追踪采集（按 BOOKLINT_EVAL_CAPTURE 控制）
│   │   │   ├── probe.py         # 模型工具调用探针与 Token 用量结构
│   │   │   ├── review.py        # 校对循环状态、Decision / Outcome 模型
│   │   │   └── skills/          # 内置技能正文（navigation、proofreading）
│   │   ├── scheduler/           # 后台持久化调度与多 Agent 编排
│   │   │   ├── runtime.py       # 独立进程内调度循环与租约接管
│   │   │   ├── sessions.py      # 会话历史与 FIFO 任务认领
│   │   │   ├── checkpoint.py    # LangGraph 步骤检查点与预览凭证
│   │   │   ├── inbox.py         # 运行中引导、提问挂起/唤醒与 SSE 事件日志
│   │   │   ├── policy.py        # 单次任务的上下文与自主模式策略
│   │   │   ├── task_tools.py    # 计划、便签、技能、证据回读与 ask_user 工具
│   │   │   ├── notes.py         # 按书隔离的 Markdown 便签仓储
│   │   │   ├── scope.py         # 书目搜索与用户确认引用授权
│   │   │   ├── team.py          # 子任务监督器与并发控制
│   │   │   ├── worker.py        # 冻结快照的只读子 Agent LangGraph
│   │   │   ├── management.py    # delegate_task、send_message、wait_agent、cancel_task 与提案工具
│   │   │   ├── ledger.py        # 父任务租约围栏与子任务账本
│   │   │   ├── proposals.py     # 基于版本基线的私有草稿与提案回放
│   │   │   ├── report.py        # 覆盖范围核对、Markdown 报告与 ZIP 交付打包
│   │   │   ├── stream.py        # 受控流式输出（仅公开摘要字段）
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
│   │       ├── context.sql      # v4：book_notes / note_operations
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
        ├── AgentPanel.tsx       # Agent 对话面板、提案审阅与报告交付
        ├── Composer.tsx         # 输入框、上传、@ 引用与模式切换
        ├── AgentBooks.tsx       # 对话内引用书籍选择器
        ├── Shelf.tsx            # 书籍管理（列表/书架、批量操作与版本恢复）
        ├── History.tsx          # 侧栏会话搜索、置顶、重命名与删除
        ├── PersonalSettings.tsx # 外观、快捷键、模型选择与自定义指令
        ├── Usage.tsx            # Token 用量汇总页
        ├── useSession.ts        # 会话快照与 SSE 事件流断线重连
        ├── preferences.ts       # 浏览器本地偏好与草稿暂存
        ├── agentEvents.ts       # SSE 事件归并逻辑
        ├── Reader.tsx           # 阅读预览、EPUBCheck 校验与重复标点复核
        ├── playgroundTools.ts   # /dev 参数模板、搜索命中转换与提交条件
        └── Playground.tsx       # /dev 开发者工具工作台
```

## 核心调用关系

- **后台调度与交付**：`sessions.py` 写入 `agent_sessions` 与 `agent_runs` 后唤醒 `scheduler/runtime.py`。调度器按租户和模型限制并发，持久化 LangGraph 检查点和 SSE 事件（`agent_events`），断连不影响执行；异常退出在租约到期后接管，连续三次过期或执行报错则暂停。
- **主子 Agent 协作**：子任务在 `worker.py` 中基于冻结快照运行，仅可调用只读、预览和技能/证据回读工具；主 Agent 通过 `read_proposal` 与 `review_proposal` 审阅提案并写入私有草稿，任务结束时统一复检有净变化的版本并在事务内提交工作版本。
- **用量追踪**：`scheduler/usage.py` 将每次主 Agent、子 Agent 与压缩模型的调用写入 `agent_model_calls`，独立于检查点和最终报告，中断任务也能保留已知 Token。
- **持久化书库与批量操作**：`BookWorkspace` 组合 `FileStore`、`ObjectStore`、`PostgresBookRepository` 和 `apply_batch`；`shelf.py` 负责封面读取、批量 ZIP 导出及在锁保护下校验活动任务占用后的事务性删除。
- **阅读与临时工具**：`app.py` 经线程池调用 `epub.inspect_book`、`tools.run_tool` 和 `validation.validated`（`BoundedSemaphore(1)` 控制 EPUBCheck 单并发）。

## 文件级工作版本设计

- **原书保留**：原书按上传字节完整保存；每次导入同时将 ZIP 条目写入租户独立的 `disk-objectstore`。
- **清单快照**：PostgreSQL 的 `book_versions.manifest` 使用 JSONB 数组记录路径、对象摘要、未压缩长度和压缩方式（数组顺序即条目顺序）。版本与清单内容绑定，恢复只切换当前指针。
- **按需打包**：工具直接读取快照，预览仅在内存中叠加变更，提交只写入变化对象。原书校验使用原始 ZIP，工作版本仅在执行 `check` 或下载时才打包；资源差异直接对比清单中的摘要。
- **容错导入**：书库先校验 ZIP 安全性（要求至少含合法 `mimetype`、`META-INF/container.xml` 或 `.opf` 之一）。包结构解析失败时以 `container_only` 状态入库并按路径诊断；独立接口 `/api/epub/inspect` 仍严格解析。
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

- **预览与提交分离**：工具注册表中的 `edit` 只生成内存预览；书库的 `POST /api/books/{book_id}/patches` 单独调用 `commit_edits`，工作空间会重新核对版本并应用补丁。`diff` 由 `tools/comparison.py` 计算，无需提交权限。
- **模型侧隔离**：`tools/agent.py` 仅开放 `6` 个只读工具和 `5` 个预览工具，经 `tools/anchors.py` 解析原文锚点后复用 `preview_batch`，不暴露 `edit` 或 `commit_edits`。
- **多书授权隔离**：`search_library` 只返回书目元数据；新增内容访问必须经用户通过 `POST /api/sessions/runs/{run}/references/{token}` 确认（即使 `automatic` 模式也不例外）。
- **界面不是授权**：工作台仅允许确认当前文件、本次成功预览且未修改的参数；这只属于交互保护，后端提交接口仍可直接调用。
- **身份边界**：租户由服务端依赖提供，HTTP 参数与请求头不能切换租户；当前免登录实例仅限本机，未实现账号登录体系。
