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
