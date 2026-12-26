# booklint-agent

本地 EPUB 检查与修复应用（FastAPI + Python 3.12 / React 19 + TypeScript），正在开发中。

当前已支持：
- 单本 EPUB 只读预览、按阅读顺序切换章节与全文精确搜索
- EPUBCheck 前后校验、单处重复中文标点审核与修订版导出
- 开发者工作台（`/dev`）及 7 个工具：`inspect`、`list`、`read`、`search`、`check`、`edit`、`diff`
- 按租户隔离的 disk-objectstore 文件级工作空间、PostgreSQL 版本清单与 RLS（`storage/postgres.py`）和工作副本服务（`workspace.py`）
- 工作台支持容错导入、源码搜索与替换、导航目标检查，以及新增、移动和受控删除书内文件
- 持久化书库 API（`/api/books`）、批量补丁预览与提交、版本恢复和下载

阅读页临时处理文件，工作台可显式入库并预览、提交和比较工作版本。尚未接入自动校对 Agent、模型调用或登录体系。

## 快速启动

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
docker compose up -d --build --wait
```

访问 <http://127.0.0.1:18080>（阅读页）或 <http://127.0.0.1:18080/dev>（工具工作台）。当前无登录功能，仅限本机访问。

## 文档索引

- [部署与开发启动](docs/getting-started.md) — Docker 部署、源码启动、环境变量与解析限制
- [HTTP 接口与工具](docs/tools.md) — API 路由、7 个工具的参数说明与错误码
- [后端与项目架构](docs/architecture.md) — 模块职责、调用关系与当前边界
- [贡献指南](CONTRIBUTING.md) — 提交前检查与开发规范
- [AGENTS.md](AGENTS.md) — 仓库编码约定与自动化检查清单
