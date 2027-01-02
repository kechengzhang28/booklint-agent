# booklint-agent

在本机管理 EPUB，和 Agent 对话检查或修复一本或多本书。可以先只读检查，再决定是否允许保存；修订后可比较版本、恢复旧版并导出 EPUB。

[更新日志](CHANGELOG.md) · [贡献指南](CONTRIBUTING.md) · [MIT 许可证](LICENSE)

## 设计理念

让模型能力的提升自然转化为产品能力的提升。BookLint 提供可靠的 EPUB 工具、清晰的授权边界和可复查的结果。主 Agent 根据用户目标决定检查顺序、任务分工和修复方式。详见 [Harness 设计原则](docs/architecture.md#harness-设计原则)。

## 快速启动

准备 Docker Compose。首次部署将 `.env.example` 复制为 `.env`，为 `POSTGRES_PASSWORD` 和 `BOOKLINT_DB_PASSWORD` 分别设置独立随机密码。已有部署保留原管理员密码，只补充应用密码，停止旧应用后再升级。旧版 `/data/.booklint-db` 不再读取。

使用已有 PostgreSQL 时，请按[外部数据库部署](docs/getting-started.md#外部-postgresql)配置受限应用角色和迁移连接，并使用 `compose.external.yaml`。

使用 Agent 前，将 `config/settings.example.toml` 复制为 `config/settings.toml`，设置默认模型和模型池。把供应商密钥写入 `.env` 中与 `api_key_env` 同名的变量，勿提交这两个文件。自定义密钥变量名须在 `compose.yaml` 的 `app.environment` 中显式转发，详情见[快速开始](docs/getting-started.md)。

```sh
docker compose up -d --build --wait
```

打开 [本地首页](http://127.0.0.1:18080)。当前没有登录功能，请仅在本机可信环境访问。

1. **书籍管理**：导入 EPUB（支持列表与书架视图、搜索、批量导出 ZIP 和删除），选中一本或多本发起对话。
2. **Agent 对话**：产品首页默认允许保存修复，HTTP 接口默认仅检查（`mode: "report"`）。发送前可切换「仅检查」或「允许修复」，并查看任务进度、修改记录、报告及交付包。
3. **验证与实验**：使用 [booklint-eval](evaluation/README.md) 验证公开样书套件、模拟用户操作和按目录复跑实验。实际运行会向配置的模型发送内容，可能产生费用。

## 离线验证

已配置模型池后，在仓库根目录执行以下命令。校验配置不会请求模型。

```sh
uv run --project backend --locked pytest -q
uv run --project evaluation --locked pytest evaluation/tests -q
uv run --project evaluation --locked booklint-eval validate benchmark
```

模型探针、单书/浏览器演练、PostgreSQL 与 Docker 验收见[测试与回归](docs/testing.md)和[贡献指南](CONTRIBUTING.md)。

## 文档索引

- [快速开始](docs/getting-started.md) — Docker 部署、源码启动、环境变量、样书说明与解析限制
- [核心概念](docs/concepts.md) — 两种版本摘要、三态诊断与预览/提交机制
- [端到端修复流程](docs/guides/repair-workflow.md) — 用《灯塔来信》样书走通诊断、定位、修改与导出
- [HTTP 接口](docs/reference/http-api.md) — 全部 API 路由、书库/会话接口与错误状态码
- [书库工具](docs/reference/tools.md) — 7 个工具的参数说明与使用方式（含 `diff` 的 `source` 视图）
- [模型工具适配层](docs/reference/agent-tools.md) — EPUB 适配层白名单、调度层工具、锚点解析与错误恢复
- [后端与项目架构](docs/architecture.md) — 系统鸟瞰、模块边界、硬不变量检查表与代码寻路入口
- [Agent 调度与运行机制](docs/design/agent-runtime.md) — 任务状态机、中间件链、`autonomy` 差异、循环保护与 SSE 同步
- [EPUB 内核与版本存储](docs/design/epub-and-storage.md) — XHTML Run 安全回写、CAS 清单与乐观锁并发、关键架构取舍（ADR）
- [运维、备份与恢复](docs/guides/operations.md) — 持久化结构、迁移清单（v1–v10）与冷备恢复
- [测试与回归](docs/testing.md) — 本地测试、数据库验收、Docker E2E、组合回归与模型演练
- [贡献指南](CONTRIBUTING.md) — 提交前检查、文档写作约定与开发规范
- [AGENTS.md](AGENTS.md) — 仓库编码约定与自动化检查清单
