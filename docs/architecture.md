# 后端与项目架构

本文描述当前仓库**已实现**的模块结构、核心调用链与权限边界。

## 从会话到交付

- **Phase 3**　FastAPI 的 `sessions.py` 创建会话与任务。`scheduler/` 在后台调度 LangChain 与 LangGraph，持久化检查点和事件。主 Agent 决定是否采用子任务提案，逐书复检和保存。
- **Phase 4**　`Product.tsx` 组织首页，`AgentPanel.tsx` 提交任务，`useSession.ts` 订阅事件。重连时用快照和游标恢复状态，详见[会话接口](./reference/http-api.md#运行中消息与事件流)。
- **Phase 5**　独立的 `evaluation/` 通过 HTTP 或浏览器驱动产品。每轮使用独立 Compose 项目，每次运行使用不同租户的应用进程。生产镜像不安装实验包。

## 请求与数据流概览

```text
  浏览器 / 客户端
    ├── 临时预览 (/dev) ──────────▶ app.py (/api/epub/*)
    │                            ├── inspect ──▶ epub.inspect_book (严格解析)
    │                            └── validate / revise ──▶ patch.apply_patch + validation.validated (EPUBCheck)
    │
    ├── 临时工具 (/dev) ─────▶ app.py (/api/dev/tools/*)
    │                            └── tools.run_tool (inspect / list / read / search / check)
    │
    └── 持久化书库 (/dev) ───▶ library.py (/api/books/*)
                                 ├── /tools/{name} ──▶ BookContext ──▶ tools.run_tool (含 edit 预览 / diff)
                                 ├── /preview      ──▶ revisions.edit (内存预览，不写入)
                                 ├── /patches      ──▶ revisions.commit_edits ──▶ BookWorkspace.commit_batch
                                 └── /download     ──▶ 原书直出 / 修订版经 EPUBCheck 守卫

  Python 模型适配层
    └── tools/agent.py ──▶ tools/anchors.py ──▶ preview_batch (仅 6 只读 + 5 预览，无提交权限)
```

## 目录概览

```text
booklint-agent/
├── backend/
│   ├── pyproject.toml           # 依赖与 Ruff 规则配置
│   ├── smoke.py                 # 冒烟测试（首页、JS 资源、健康检查）
│   ├── src/booklint/
│   │   ├── app.py               # FastAPI 路由、流式收包（64 MiB）与异常映射
│   │   ├── library.py           # 书库、工作版本和下载路由
│   │   ├── migrate.py           # 一次性迁移与角色授权
│   │   ├── patch.py             # 原版坐标批量补丁引擎与全书回读校验
│   │   ├── validation.py        # EPUBCheck 子进程封装与导出守卫
│   │   ├── workspace.py         # BookWorkspace 工作副本服务（协调存储与补丁）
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
│   │   │   ├── comparison.py    # diff 资源和正文比较
│   │   │   ├── revisions.py     # BookContext、edit 预览与独立 commit_edits
│   │   │   ├── anchors.py       # 原文锚点解析与 Batch 构建
│   │   │   └── agent.py         # 模型工具白名单、Schema 和结构化错误
│   │   └── storage/             # 持久化层
│   │       ├── cas.py           # 每租户独立的 disk-objectstore
│   │       ├── files.py         # 按租户隔离的内容寻址文件存储
│   │       ├── schema.sql       # books / book_versions 表与 RLS 策略
│   │       └── postgres.py      # psycopg 仓储与乐观锁版本更新
│   └── tests/                   # 单元测试、PostgreSQL 验收与 Docker 端到端测试
├── evaluation/                 # 独立实验包、场景、套件与测试
└── frontend/
    ├── biome.json               # Biome 检查与格式配置
    └── src/
        ├── Reader.tsx           # 阅读预览、EPUBCheck 校验与重复标点复核
        ├── playgroundTools.ts   # 参数模板、搜索命中转换与提交条件
        └── Playground.tsx       # /dev 开发者工具工作台
```

## 核心调用关系

- **阅读与预览**：`app.py` 经 `process()` 在线程池调用 `epub.inspect_book`。
- **临时上传工具**：`app.py` 校验 `X-Tool-Args` 后，经 `tools.run_tool` 分发至 `inspect`、`catalog`、`read`、`search` 或 `check`。
- **校验与修订**：`app.py` 调用 `validation.validated`，通过 `BoundedSemaphore(1)` 控制单并发；修订时先运行 `patch.apply_patch`（含全书回读校验），再对比修改前后的 EPUBCheck 结果。
- **持久化工作副本**：`BookWorkspace` 组合 `FileStore`、`ObjectStore`、`PostgresBookRepository` 和 `apply_batch`，提供 `import_book`、`load_book`、`list_versions`、`commit_batch`、`restore`。文件成功写入后，数据库事务按当前版本条件更新指针并登记新清单；并发冲突可能留下未引用对象，但不会发布部分修改。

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
- **界面不是授权**：工作台仅允许确认当前文件、本次成功预览且未修改的参数；这只属于交互保护，后端提交接口仍可直接调用。接入 Agent 时须将提交接口保留在可信调用方。
- **身份边界**：租户由服务端依赖提供，HTTP 参数与请求头不能切换租户；免登录实例仅限本机，已接入 Agent 调度，未实现登录体系。
