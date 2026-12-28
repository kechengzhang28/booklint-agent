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

## Phase 3.1 模型工具调用验证

在仓库根目录将 [示例配置](config/settings.example.toml) 复制为 `config/settings.toml`。已有配置时保留原文件。设置 `default_model` 或通过 `--model` 指定池中 ID。以 DeepSeek 为例，在根目录 `.env` 添加 `DEEPSEEK_API_KEY`，保留数据库配置。不要提交密钥、本机配置或实例指令。

```sh
uv run --project backend --locked --env-file .env python -m booklint.agent.probe --model deepseek
```

此开发命令会向选定模型发送测试提示和可选的 `config/BOOKLINT.md`，可能产生费用。只提供随机码工具，不读取 EPUB。一次工具调用后模型原样返回随机码才通过。退出码 0 表示通过，1 表示执行或校验失败，2 表示配置错误。报告展示每次请求的输入输出 Token。可填写每百万 Token 的美元单价估算费用，未配置价格或用量缺失时费用为 null，未区分缓存等优惠。

支持 `openai`、`anthropic`、`google-genai`、`deepseek`、`ollama` 和 `openai-compatible`。前四种需填写 `api_key_env` 环境变量名。兼容接口必须显式提供 `base_url`，无密钥时省略 `api_key_env`。Ollama 使用本地服务。每个条目的 `max_concurrency_per_tenant` 为正整数，调度层后续接入。此入口仅用于本地开发，不改变现有 Web 服务启动方式。

## Phase 3.2 单书 Agent 开发演练

配置上述模型池的 default_model、对应密钥、Java 和 EPUBCHECK_JAR 后，在仓库根目录执行：

```sh
uv run --project backend --locked --env-file .env python backend/tests/live_review.py
```

此命令向默认模型发送自制两章样书的工具结果及可选实例指令，会产生模型用量。脚本注入一处目录断链，模型自主检查并选择预览。应用验证预览归属和版本，运行 EPUBCheck 对照复检，通过后才提交工作版本。脚本回读并逐文件比对完好样书，检查原始字节未变。出现不一致时演练失败。临时 CAS 和内存版本索引在演练后丢弃，不连接用户书库。

`review_book` 由调用方绑定单书与授权，默认 report 仅检查。repair 单轮最多采用一个同类预览批次。模型可以放弃存疑修改，不能直接提交补丁。运行结果记录工具名、错误码、模型用量及保存版本。此入口尚未接入 Web、任务调度或持久化会话。离线测试使用脚本模型并模拟 EPUBCheck，无需密钥或 Java。

## 文档索引

- [快速开始](docs/getting-started.md) — Docker 部署、源码启动、环境变量与解析限制
- [核心概念](docs/concepts.md) — 两种版本摘要、三态诊断与预览/提交机制
- [端到端修复流程](docs/guides/repair-workflow.md) — 用《灯塔来信》样书走通诊断、定位、修改与导出
- [HTTP 接口](docs/reference/http-api.md) — API 路由、书库接口与错误状态码
- [工作台工具](docs/reference/tools.md) — 7 个工具的参数说明与使用方式
- [模型工具适配层](docs/reference/agent-tools.md) — Python 适配层白名单、锚点解析与错误恢复
- [后端与项目架构](docs/architecture.md) — 数据流、模块职责与权限边界
- [运维、备份与恢复](docs/guides/operations.md) — 持久化结构、清单升级与冷备恢复
- [测试与回归](docs/testing.md) — 本地测试、数据库验收、Docker E2E 与组合回归
- [贡献指南](CONTRIBUTING.md) — 提交前检查与开发规范
- [AGENTS.md](AGENTS.md) — 仓库编码约定与自动化检查清单
