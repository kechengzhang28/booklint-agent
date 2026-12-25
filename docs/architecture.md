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
│   │   ├── epub/                # 安全读取内核
│   │   │   ├── container.py     # 大小/条目限制、open_epub、resolve、parse
│   │   │   ├── xhtml.py         # 块边界与内联文本 Run 提取
│   │   │   └── inspector.py     # manifest、资源统计与 spine 解析
│   │   ├── tools/               # 只读工具注册表
│   │   │   ├── __init__.py      # TOOLS 注册表与 run_tool
│   │   │   ├── common.py        # ToolError 与共享源码读取辅助
│   │   │   ├── inspect.py       # inspect 工具
│   │   │   ├── catalog.py       # list 工具
│   │   │   ├── read.py          # read 工具
│   │   │   ├── search.py        # search 工具
│   │   │   └── check.py         # check 工具（EPUBCheck 只读诊断）
│   │   ├── patch.py             # 内存单补丁引擎与全书回读校验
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
- **只读工具**：`app.py` 校验 `X-Tool-Args` 后经 `tools.run_tool` 分发到 `inspect`、`catalog`、`read`、`search`、`check`。
- **校验与修订**：`app.py` 调用 `validation.validated`，通过 `BoundedSemaphore(1)` 控制单并发；修订时先运行 `patch.apply_patch`（含全书回读校验），再对比修订前后两次 EPUBCheck 结果。
- **持久化工作副本**：`BookWorkspace` 组合 `FileStore`、`PostgresBookRepository` 和 `apply_patch`，提供 `import_book`、`load_book`、`list_versions`、`commit_patch`。

## 当前边界与未接入项

- **HTTP 接口仍为无状态**：`storage/` 和 `workspace.py` 已完成实现与单元测试，但尚未接入 `app.py` 路由或受限数据库业务角色；当前上传的 EPUB 均在内存中处理，服务端不保存。
- **修订能力受限**：`patch.apply_patch` 支持单文本节点及可定位的跨标签修改，但 HTTP 接口 `/api/epub/revise` 仅开放重复中文逗号/句号的合并规则。
- **暂无 Agent 编排与登录**：尚未接入 LLM 模型调用或账号体系，免登录实例仅限本机使用。
