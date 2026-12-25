# booklint-agent

本地 EPUB 检查与修复应用，正在开发中。当前支持单本 EPUB 只读预览、按阅读顺序切换章节和全文精确搜索。尚未接入自动校对、模型或持久化书库。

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

## EPUB 预览与修改内核

在首页选择 EPUB。浏览器将文件发送到当前服务的 POST /api/epub/inspect，服务在内存中解析，返回版本摘要和纯文本。界面编号为阅读顺序号与段落号（均从 1 开始）。搜索仅覆盖成功读取的 XHTML，未读取条目在章节列表中标记。预览不执行书内脚本，也不还原原书排版。

文件上限 64 MiB，最多 10000 个 ZIP 条目，解压总量上限 256 MiB。每个 XML 文档最多 8 MiB，解析预算共 32 MiB，最多 5000 个阅读条目和 15 万段。暂不支持加密书籍或自定义 XML 实体。

后端 booklint.patch.apply_patch 接受原书字节和一条已授权的 Patch，按版本、章节、段落、从零开始的 Unicode 字符偏移及原文核对后返回新 EPUB 字节。仅支持 UTF-8 单文本节点替换，修改章节会重新序列化。跨标签修改、签名或加密资源、未完整读取的章节会阻止修改。回读核对段落差异仅属内部检查，尚未集成 EPUBCheck。此能力未开放到 HTTP 或界面。