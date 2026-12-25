# booklint-agent

本地 EPUB 检查与修复应用，正在开发中。当前预览版提供连接状态页面和 FastAPI 健康检查，尚未实现 EPUB 导入、校对或模型调用。

## Docker 部署

安装支持 Compose 2.20.2 或更高版本的 Docker。在仓库根目录首次部署时创建 `.env`，将 `POSTGRES_PASSWORD` 设置为随机密码。已有配置时跳过这一步。也可用下面的命令生成（文件已存在时拒绝覆盖）。

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
```

```sh
docker compose up -d --build --wait
docker compose ps
```

打开 [BookLint](http://127.0.0.1:18080) 或 [健康检查](http://127.0.0.1:18080/api/health)。在 `.env` 新起一行设置 `BOOKLINT_PORT=18081` 可更换端口，重新执行启动命令生效。当前版本没有登录功能，仅限本机访问。

- 应用容器以非 root 用户运行，前端由 FastAPI 托管。书库卷挂载在 `/data`，供后续使用。
- PostgreSQL 17 的服务名为 `db`，数据库名为 `booklint`，仅容器网络可访问。当前只部署数据库，尚无业务表或应用数据库连接。健康检查分别检测 HTTP 服务和数据库就绪状态。
- `POSTGRES_PASSWORD` 是数据库首次初始化时使用的管理员密码。请妥善保存，修改环境变量不会更新已有数据库中的密码。
- 使用 `docker compose logs --tail 100` 排查故障。使用 `docker compose down` 停止并保留数据卷。添加 `-v` 会删除数据卷。

## 源码启动（开发用）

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
