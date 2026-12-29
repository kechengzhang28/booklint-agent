# booklint-agent

在本机管理 EPUB，和 Agent 对话检查或修复一本或多本书。可以先只读检查，再决定是否允许保存；修订后可比较版本、恢复旧版并导出 EPUB。

## 快速启动

准备 Docker Compose。首次部署在仓库根目录生成数据库密码，已有 `.env` 时跳过第一条命令。

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
```

使用 Agent 前，将 `config/settings.example.toml` 复制为 `config/settings.toml`，设置默认模型和模型池。把供应商密钥写入 `.env` 中与 `api_key_env` 同名的变量，勿提交这两个文件。自定义密钥变量名须在 `compose.yaml` 的 `app.environment` 中显式转发，详情见[快速开始](docs/getting-started.md)。

```sh
docker compose up -d --build --wait
```

打开 [本地首页](http://127.0.0.1:18080)。当前没有登录功能，请仅在本机可信环境访问。

1. **书籍管理**：导入 EPUB（支持列表与书架视图、搜索、批量导出 ZIP 和删除），选中一本或多本发起对话。
2. **Agent 对话**：产品首页默认允许保存修复，`/dev` 工作台与 HTTP 接口默认仅检查（`mode: "report"`）。发送前可切换「仅检查」或「允许修复」，并查看任务进度、修改记录、报告及交付包。
3. **验证与实验**：使用 [booklint-eval](evaluation/README.md) 验证公开样书套件、模拟用户操作和复跑本地基准。实际运行会向配置的模型发送内容，可能产生费用。

## 离线验证

已配置模型池后，在仓库根目录执行以下命令。校验配置不会请求模型。

```sh
uv run --project backend --locked pytest -q
uv run --project evaluation --locked pytest evaluation/tests -q
uv run --project evaluation --locked booklint-eval validate smoke
uv run --project evaluation --locked booklint-eval validate full
```

[开发者工作台](http://127.0.0.1:18080/dev) 保留临时阅读、搜索和逐项工具调试。模型探针、单书/浏览器演练、PostgreSQL 与 Docker 验收见[测试与回归](docs/testing.md)和[贡献指南](CONTRIBUTING.md)。

## 文档索引

- [快速开始](docs/getting-started.md) — Docker 部署、源码启动、环境变量、样书说明与解析限制
- [核心概念](docs/concepts.md) — 两种版本摘要、三态诊断与预览/提交机制
- [端到端修复流程](docs/guides/repair-workflow.md) — 用《灯塔来信》样书走通诊断、定位、修改与导出
- [HTTP 接口](docs/reference/http-api.md) — 全部 API 路由、书库/会话接口与错误状态码
- [工作台工具](docs/reference/tools.md) — 7 个工具的参数说明与使用方式（含 `diff` 的 `source` 视图）
- [模型工具适配层](docs/reference/agent-tools.md) — EPUB 适配层白名单、调度层工具、锚点解析与错误恢复
- [后端与项目架构](docs/architecture.md) — 数据流、完整目录结构、模块职责与权限边界
- [运维、备份与恢复](docs/guides/operations.md) — 持久化结构、迁移清单（v1–v9）与冷备恢复
- [测试与回归](docs/testing.md) — 本地测试、数据库验收、Docker E2E、组合回归与模型演练
- [贡献指南](CONTRIBUTING.md) — 提交前检查、文档写作约定与开发规范
- [AGENTS.md](AGENTS.md) — 仓库编码约定与自动化检查清单
