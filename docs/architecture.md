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
│   │   │   ├── container.py     # 大小/条目限制、open_epub、resolve、parse
│   │   │   ├── xhtml.py         # 块边界与内联文本 Run 提取
│   │   │   └── inspector.py     # manifest、资源统计与 spine 解析
│   │   ├── tools/               # 工具注册表
│   │   │   ├── __init__.py      # TOOLS 注册表与 run_tool
│   │   │   ├── common.py        # ToolError 与共享源码读取辅助
│   │   │   ├── inspect.py       # inspect 工具
│   │   │   ├── catalog.py       # list 工具
│   │   │   ├── read.py          # read 工具
│   │   │   ├── search.py        # search 工具
│   │   │   ├── revisions.py     # 工作副本上下文、edit 和 diff
│   │   │   └── check.py         # check 工具（EPUBCheck 只读诊断）
│   │   ├── patch.py             # 原版坐标批量补丁引擎与全书回读校验
│   │   ├── validation.py        # EPUBCheck 子进程封装与导出守卫
│   │   ├── storage/             # 持久化基础层（已实现并单测）
│   │   │   ├── files.py         # 按租户隔离的内容寻址文件存储
│   │   │   ├── schema.sql       # books / book_versions 表与 RLS 策略
│   │   │   └── postgres.py      # psycopg 仓储与乐观锁版本更新
│   │   └── workspace.py         # BookWorkspace 工作副本服务（协调存储与补丁）
│   └── tests/                   # pytest 单元测试
└── frontend/
    ├── biome.json               # Biome 检查与格式配置
    └── src/
        ├── Reader.tsx           # 阅读预览、EPUBCheck 校验与重复标点复核
        └── Playground.tsx       # /dev 开发者工具工作台
```

## 核心调用关系

- **阅读与预览**：`app.py` 经 `process()` 在线程池调用 `epub.inspect_book`。
- **临时上传工具**：`app.py` 校验 `X-Tool-Args` 后经 `tools.run_tool` 分发到 `inspect`、`catalog`、`read`、`search`、`check`。
- **校验与修订**：`app.py` 调用 `validation.validated`，通过 `BoundedSemaphore(1)` 控制单并发；修订时先运行 `patch.apply_patch`（含全书回读校验），再对比修订前后两次 EPUBCheck 结果。
- **持久化工作副本**：`BookWorkspace` 组合 `FileStore`、`PostgresBookRepository` 和 `apply_batch`，提供 `import_book`、`load_book`、`list_versions`、`commit_batch`、`restore`。文件成功写入后，事务以当前版本为条件更新指针并登记版本。并发冲突可能留下未引用文件，不会发布部分修改。

## 当前边界与未接入项

- **按需持久化**。只有书库 API 会保存书籍。工作台显式入库后通过 `BookContext` 调用七个工具，默认临时上传，阅读页仅支持重复中文逗号和句号复核。
- **正文修订**。批量提交仅处理可定位的 UTF-8 正文。拒绝签名、加密、解析不完整及无法安全映射的跨标签修改。工作版本允许继续编辑，导出修订版时与原书对比 EPUBCheck 诊断。
- **身份边界**。租户由服务端依赖提供，HTTP 参数和请求头不能切换租户。免登录仅限本机，未接入 Agent 编排或账号体系。
