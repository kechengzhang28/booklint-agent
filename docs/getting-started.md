# 部署与开发启动

## Docker 部署

需要支持 Compose 2.20.2 或更高版本的 Docker。首次部署时在仓库根目录创建 `.env`，将 `POSTGRES_PASSWORD` 设为随机密码。已有配置时跳过这一步。

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
```

启动并查看状态：

```sh
docker compose up -d --build --wait
docker compose ps
```

- 应用地址：<http://127.0.0.1:18080>
- 开发者工作台：<http://127.0.0.1:18080/dev>
- 健康检查：<http://127.0.0.1:18080/api/health>

当前版本没有登录功能，仅限本机访问。

### 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | PostgreSQL 17 首次初始化密码（必填，修改不会更新已有数据库） | 无 |
| `BOOKLINT_PORT` | 宿主机映射端口，变更后重新执行启动命令生效 | `18080` |
| `EPUBCHECK_JAR` | 源码模式下指向官方 `epubcheck.jar`（保留相邻 `lib/` 目录） | Docker 内置 5.4.0 |

### 常用运维命令

- 查看日志：`docker compose logs --tail 100`
- 停止并保留数据卷：`docker compose down`
- 停止并删除数据卷：`docker compose down -v`（会清空书库卷 `/data` 和数据库卷）

应用容器以非 root 用户（`10001:10001`）运行，书库卷挂载在 `/data`。PostgreSQL 17 服务名为 `db`，数据库名为 `booklint`，仅在容器网络内可达。

## 源码启动（开发用）

环境要求：Python 3.12、`uv`、Node.js 24 或 26、`pnpm 11.25.0`。

```sh
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run --project backend --locked booklint
```

访问 <http://127.0.0.1:8000>。前端构建会清空并重新生成 `backend/src/booklint/static/`，不要手动编辑该目录。

### 前后端热重载

在两个终端分别运行：

```sh
uv run --project backend uvicorn booklint.app:app --reload
```

```sh
pnpm --dir frontend dev
```

Vite 开发服务器会将 `/api` 请求代理到本机 `8000` 端口。

### 源码模式启用 EPUBCheck

需本机安装 Java，并设置环境变量 `EPUBCHECK_JAR` 指向 EPUBCheck 发行包中的 `epubcheck.jar`。校验器不可用时仍可正常预览和搜索，但导出修订版会被阻止（返回 HTTP 503）。

## 资源与解析限制

- 单文件上限 `64 MiB`（超限返回 HTTP 413）
- ZIP 最多 `10000` 个条目，解压总量上限 `256 MiB`
- 单个 XML 文档上限 `8 MiB`，单本解析总预算 `32 MiB`
- 最多 `5000` 个阅读条目（spine）、`150000` 段正文
- 暂不支持加密书籍、签名修改或自定义 XML 实体
