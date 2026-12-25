# booklint-agent

本地 EPUB 检查与修复应用，正在开发中。当前预览版提供连接状态页面和 FastAPI 健康检查，尚未实现 EPUB 导入、校对或模型调用。

## 本地启动

准备 Python 3.12、uv、Node.js 24 或 26 和 pnpm 11.25.0。在仓库根目录执行以下命令。

```sh
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run --project backend --locked booklint
```

访问 [本地应用](http://127.0.0.1:8000) 查看连接状态。按 Ctrl+C 停止。下次启动只需最后一条命令。前端有改动时重新构建。

## 开发

- `backend/` 包含 Python 应用和测试。开发时在此目录运行 `uv run uvicorn booklint.app:app --reload`。
- `frontend/` 包含 React 和 TypeScript 界面。另开终端在此目录运行 `pnpm dev`，访问 Vite 输出的地址。开发服务器将 `/api` 请求代理至本机 8000 端口。
- Vite 构建时会清空并重新生成 `backend/src/booklint/static/`。该目录仅存放生成文件。

参阅[贡献指南](CONTRIBUTING.md)。
