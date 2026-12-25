# 贡献指南

先按 [README](README.md) 安装依赖。每次改动尽量聚焦一个问题，在拉取请求中说明预期行为、测试方式和结果。修改依赖时一并更新对应锁文件。

## 提交前检查

在仓库根目录运行以下命令。

```sh
pnpm --dir frontend check
pnpm --dir frontend test
pnpm --dir frontend build
cd backend
uv sync --locked
uv run ruff check
uv run ruff format --check
uv run pytest -q
uv run python smoke.py
```

前端使用 Biome，可在 frontend 目录运行 `pnpm format`。后端使用 Ruff，可在 backend 目录运行 `uv run ruff format`。

测试使用自制或获准公开的样本。请勿提交私人书稿、凭证、运行日志或生成的静态文件。

## 《灯塔来信》HTTP 端到端测试

在仓库根目录运行以下命令，需要 Docker Compose 和 uv。首次构建需要下载镜像与依赖。

```sh
uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py
```

常规 pytest 收集不启动 Docker。CI 在常规测试后单独执行此命令。测试自动建立独立的 Compose 项目、随机本地端口和临时卷，通过真实 HTTP 调用应用、PostgreSQL 和 EPUBCheck，结束时清理测试资源。无需配置个人数据库或模型密钥。

测试根据 expected.json 选择检索词和预期位置，通过 search 和 read 生成补丁，验证预览、重叠拒绝、版本冲突和四种差异视图。下载后逐章比较规范化 XHTML，并检查其余资源保持原样。另有搜索截断、缺失章节与损坏链接阻止导出的用例。此套件验证工具链，不衡量模型自主发现错误的能力。跨租户访问由 test_workspace.py 和 test_postgres.py 覆盖。
