# 后端与项目架构

本文描述当前仓库**已实现**的模块结构与职责边界。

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
│   │   ├── epub/                # 安全读取内核
│   │   │   ├── snapshot.py     # 文件清单、预览和按需打包
│   │   │   ├── container.py     # 大小/条目限制、open_epub、resolve、parse
│   │   │   ├── xhtml.py         # 块边界与内联文本 Run 提取
│   │   │   ├── deletion.py      # 保护关键路径，校验删除后的保留文件引用
│   │   │   ├── relocate.py      # 基于原始路径解析 XML 与 CSS 引用，计算移动后的相对地址
│   │   │   ├── navigation.py    # XHTML 导航与 NCX 目标验证
│   │   │   ├── source.py        # 文本扩展名与源码大小上限常量
│   │   │   └── inspector.py     # manifest、资源统计与 spine 解析
│   │   ├── tools/               # 工具注册表
│   │   │   ├── __init__.py      # TOOLS 注册表与 run_tool
│   │   │   ├── common.py        # ToolError 与共享源码读取辅助
│   │   │   ├── inspect.py       # inspect 工具
│   │   │   ├── catalog.py       # list 工具
│   │   │   ├── read.py          # read 工具
│   │   │   ├── search.py        # search 工具
│   │   │   ├── agent.py         # 模型工具白名单、Schema 和错误响应
│   │   │   ├── anchors.py       # 在当前快照解析原文锚点，生成 Batch
│   │   │   ├── revisions.py     # 工作副本上下文、edit 预览和独立提交函数
│   │   │   ├── comparison.py    # diff 资源和正文比较
│   │   │   └── check.py         # check 工具（EPUBCheck 只读诊断）
│   │   ├── patch.py             # 原版坐标批量补丁引擎与全书回读校验
│   │   ├── validation.py        # EPUBCheck 子进程封装与导出守卫
│   │   ├── storage/             # 持久化层（CAS 对象库、文件存储与 PostgreSQL 仓储）
│   │   │   ├── cas.py           # 每租户独立的 disk-objectstore
│   │   │   ├── files.py         # 按租户隔离的内容寻址文件存储
│   │   │   ├── schema.sql       # books / book_versions 表与 RLS 策略
│   │   │   └── postgres.py      # psycopg 仓储与乐观锁版本更新
│   │   └── workspace.py         # BookWorkspace 工作副本服务（协调存储与补丁）
│   └── tests/                   # pytest 单元测试、PostgreSQL 验收与 Docker 端到端测试
└── frontend/
    ├── biome.json               # Biome 检查与格式配置
    └── src/
        ├── Reader.tsx           # 阅读预览、EPUBCheck 校验与重复标点复核
        ├── playgroundTools.ts   # 参数模板、搜索命中转换与提交条件
        └── Playground.tsx       # /dev 开发者工具工作台
```

## 核心调用关系

- **阅读与预览**：`app.py` 经 `process()` 在线程池调用 `epub.inspect_book`。
- **临时上传工具**：`app.py` 校验 `X-Tool-Args` 后经 `tools.run_tool` 分发到 `inspect`、`catalog`、`read`、`search`、`check`。
- **校验与修订**：`app.py` 调用 `validation.validated`，通过 `BoundedSemaphore(1)` 控制单并发；修订时先运行 `patch.apply_patch`（含全书回读校验），再对比修订前后两次 EPUBCheck 结果。
- **持久化工作副本**：`BookWorkspace` 组合 `FileStore`、`ObjectStore`、`PostgresBookRepository` 和 `apply_batch`，提供 `import_book`、`load_book`、`list_versions`、`commit_batch`、`restore`。文件成功写入后，事务以当前版本为条件更新指针并登记版本。并发冲突可能留下未引用文件，不会发布部分修改。

## 当前边界与未接入项

- **按需持久化**。只有书库 API 会保存书籍。工作台显式入库后通过 `BookContext` 调用七个工具，默认临时上传，阅读页仅支持重复中文逗号和句号复核。
- **正文修订**。批量提交仅处理可定位的 UTF-8 正文。拒绝签名、加密、解析不完整及无法安全映射的跨标签修改。工作版本允许继续编辑，导出修订版时与原书对比 EPUBCheck 诊断。
- **身份边界**。租户由服务端依赖提供，HTTP 参数和请求头不能切换租户。免登录仅限本机，未接入 Agent 编排或账号体系。

## 文件级工作版本

原书按上传字节保留。每次导入将 ZIP 条目写入租户独立的 disk-objectstore，PostgreSQL 的 book_versions.manifest 使用 JSONB 数组保存路径、对象摘要、未压缩长度和压缩方式，数组顺序保留条目顺序。工作版本与清单内容绑定，恢复只切换当前指针。

工具直接读取快照。修改预览只在内存中叠加变更，回读通过后提交只写入变化对象。数据库事务同时登记新清单并按预期版本推进指针。原书校验使用原始 ZIP，工作版本执行 check 或下载时才打包。资源差异比较直接使用清单中的摘要。

书库先校验 ZIP 安全性，并要求至少有正确的 mimetype、META-INF/container.xml 或 .opf 文件之一。包结构解析失败时允许以 container_only 状态保存原书，按路径诊断。独立检查接口 /api/epub/inspect 继续严格解析。源码补丁按路径和行列定位，复用正文补丁的版本检查、预览和提交入口。修改后回读文件并解析包结构。新增文本文件通过 create 显式声明，在内存清单中与源码替换合并验证，确认后才持久化。移动和重命名在同一清单中更新路径与引用，内容未变化的文件复用原对象。删除仅从候选版本清单移除路径，复用 XML 与 CSS 引用扫描，提交前检查保留文档和阅读顺序。对象压实和无引用对象回收是后续工作。


## 编辑工具与写入边界

工具注册表中的 `edit` 只生成内存预览。书库的 `POST /api/books/{book_id}/patches` 单独调用 `commit_edits`，工作空间重新核对版本并应用补丁。差异视图由 `tools/comparison.py` 计算，无需提交权限。模型侧适配层（`tools/agent.py`）仅开放六个只读工具和五个预览工具，经 `tools/anchors.py` 解析原文锚点后复用 `preview_batch`，不暴露 `edit` 或 `commit_edits`。

工作台仅允许确认当前文件、本次成功预览和未修改的参数。该检查属于界面交互，后端提交接口仍可直接调用。接入 Agent 时应将提交接口留在可信调用方，不能将工作台状态当作服务端授权凭证。
