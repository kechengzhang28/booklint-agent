# 快速开始

几分钟内在本地启动 `booklint-agent`。

::: warning 访问边界
当前版本没有登录体系，**仅限本机访问**（默认监听 `127.0.0.1`），请勿直接暴露到公网或共享网络。
:::

## Docker 部署（推荐）

需要支持 Compose `2.20.2` 或更高版本的 Docker。

### 1. 配置数据库密码

首次部署复制根目录 `.env.example` 为 `.env`，为 `POSTGRES_PASSWORD` 和 `BOOKLINT_DB_PASSWORD` 设置不同的随机密码。已有部署保留既有 `.env` 和管理员密码，补充 `BOOKLINT_DB_PASSWORD` 后先停止旧应用，再执行升级。迁移会设置本地 `booklint_app` 密码。旧卷中的 `.booklint-db` 不再使用。

### 2. 配置模型并启动服务

启用对话需要将 `config/settings.example.toml` 复制为 `config/settings.toml`，设置默认模型和可选模型。供应商密钥写入本地 `.env` 中与 `api_key_env` 同名的变量，勿提交这两个文件。

::: warning 自定义密钥变量名
`compose.yaml` 默认只把 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY` 和 `BOOKLINT_MODEL_KEY` 传入应用容器。如果 `config/settings.toml` 使用了其他 `api_key_env` 名称，请在 `compose.yaml` 的 `app.environment` 中显式转发。
:::

使用宿主机上的模型服务时注意容器内的 `localhost` 指向容器本身。未配置模型时仍可管理书籍、比较版本和导出。

```sh
docker compose up -d --build --wait
docker compose ps
```

启动后可访问：

- 新对话与书籍管理：<http://127.0.0.1:18080>
- 健康检查：<http://127.0.0.1:18080/api/health>

应用容器以非 root 用户（`10001:10001`）运行，书库卷挂载在 `/data`。PostgreSQL 17 服务名为 `db`，数据库名为 `booklint`，仅在容器网络内可达。

### ChatGPT 订阅（个人本地 Docker，可选）

此方式通过 [Sign in with ChatGPT](https://developers.openai.com/siwc/token-sharing-open-source) 使用个人订阅额度。仅在自己控制的单用户实例启用。能使用本实例模型池的人都能消耗该账号的额度。多人部署请使用独立的 API 凭据。

在仓库根目录创建独立授权卷并登录。登录命令运行期间打开终端显示的本机地址，在浏览器中授权，等待终端确认成功。回调只映射到本机，等待时间为 10 分钟。

```bash
docker volume create booklint-chatgpt-plan
docker compose -f compose.yaml -f compose.chatgpt.yaml build app
docker compose -f compose.yaml -f compose.chatgpt.yaml run --rm --no-deps -p 127.0.0.1:14557:14557 app python -m booklint.agent.chatgpt_auth login
docker compose -f compose.yaml -f compose.chatgpt.yaml run --rm --no-deps app python -m booklint.agent.chatgpt_auth models
```

确认模型列表中有对应 ID 后，将下列条目追加至 `config/settings.toml`。这不会更改默认模型。模型不可用时不会自动替换为其他模型。

```toml
[[models]]
id = "sol-medium"
provider = "chatgpt"
model = "gpt-6.2-sol"
reasoning_effort = "medium"
context_window = 1000000
max_concurrency_per_tenant = 2
```

启动时包含订阅配置文件。更新和重建服务时沿用同一命令。

```bash
docker compose -f compose.yaml -f compose.chatgpt.yaml up -d --build
```

在个人设置中选择模型。子任务与压缩默认跟随主模型，如需节省额度请分别指定其他模型。在 ChatGPT 设置中管理用量。将上面查询模型命令末尾的 `models` 改为 `status` 可检查本地授权记录，改为 `logout` 可撤销并清除授权。

令牌保存在外部卷 `booklint-chatgpt-plan` 内的受限文件中，未额外加密。持有 Docker 管理权限的用户可读取该卷。请勿将其纳入公开备份。多个本地实验共用该卷，清理实验容器不会删除授权。请求前检查过期时间并串行刷新。授权撤销或过期时须重新登录。

### 第一次检查

在「书籍管理」导入 `cases/synthetic/002-station/samples/input/input.epub`，选中它并发起对话。选择「仅检查」并发送「帮我检查目录链接」。需要修复时切换为「允许修复」，再要求修复失效链接。完成后查看修改、下载或恢复版本。

两套常用入门样书的用途（完整 16 本合成书库见仓库 `cases/synthetic/README.md`）：

- `cases/synthetic/002-station/samples/input/input.epub`：极简双章合成书，含断链和重复字，适合快速验证对话与实验套件。
- `cases/synthetic/001-lighthouse/samples/input/input.epub`：带封面与 15 处植入问题的《灯塔来信》，适合走通[端到端修复流程](./guides/repair-workflow.md)与工具链测试。

::: tip 默认模式说明
产品首页默认选中「允许修复」，HTTP 接口默认为「仅检查」（`mode: "report"`）。发送前可按需切换。
:::

主任务和子任务没有总时限。部署者可在 `settings.toml` 的每个 `[[models]]` 中设置 `request_timeout_seconds`（正整数，默认 300 秒）。每次模型调用独立计时，包含流式响应和适配器内部重试。等待模型并发名额、工具执行和等待子任务不占用该时限。上下文压缩使用压缩模型自己的时限。实验用例仍受实验配置的超时限制。

在「个人设置 → 模型」修改子任务并发上限，范围为 0 到 8，默认 3。同一用户的所有对话共享名额。调高后可以立即启动更多子任务，调低或设为 0 不打断运行中的子任务。满额时新的委派直接返回，由主 Agent 决定如何继续。模型请求仍按模型池的并发设置排队。

### 常用运维命令

| 操作 | 命令 |
| --- | --- |
| 查看最近日志 | `docker compose logs --tail 100` |
| 停止并保留数据卷 | `docker compose down` |
| 停止并清空数据卷 | `docker compose down -v`（会删除 `/data` 与数据库） |

## 源码启动（开发用）

环境要求：Python `3.12`、`uv`、Node.js `24`（CI、Docs 构建与 Dockerfile 均使用 `24`）、`pnpm 11.25.0`。

::: code-group

```sh [构建并单进程启动]
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
uv run --project backend --locked booklint
```

```sh [前后端热重载（两个终端）]
# 终端 1：后端
uv run --project backend uvicorn booklint.app:app --reload

# 终端 2：前端（自动将 /api 代理至 8000 端口）
pnpm --dir frontend dev
```

:::

访问 <http://127.0.0.1:8000>。

::: info 静态资源与持久化说明
- 前端构建会清空并重新生成 `backend/src/booklint/static/`，请勿手动编辑该目录。
- 源码模式默认未配置 `BOOKLINT_ROOT`，书库 API 会返回 `503`，但独立校验接口仍可用。持久化配置见下方外部 PostgreSQL 说明。
:::

## 外部 PostgreSQL

准备空数据库或已有 Booklint 数据库。部署者预建独立的可登录应用角色，禁止超级用户或绕过 RLS 的角色。迁移账号需要在目标库中管理表、策略、函数并授权。应用账号不应拥有迁移权限。

1. 在 `.env` 设置 `DATABASE_URL`（应用）、`MIGRATE_DATABASE_URL`（迁移）。两者指向同一数据库，使用不同账号。URI 中的特殊字符需进行百分号编码。自定义应用角色名时同步设置 `BOOKLINT_DB_USER`。
2. 启动 `docker compose -f compose.external.yaml up -d --build --wait`。该配置仅创建迁移与应用服务，迁移不会改动外部角色密码，也无需挂载书库卷。使用外部数据库时仍需为 EPUB 提供持久化存储。
3. 源码部署时单独向迁移进程提供 `MIGRATE_DATABASE_URL`、`BOOKLINT_DB_USER`，执行 `uv run --project backend python -m booklint.migrate`。应用进程设置 `DATABASE_URL` 和 `BOOKLINT_ROOT`。不要将迁移凭据传给应用。

本地和评测使用的 `compose.yaml` 固定连接项目内的 `db`，不会采用外部连接串。运行评测仍需配置两个本地密码。

### 源码模式启用 EPUBCheck

安装本机 Java，并设置环境变量 `EPUBCHECK_JAR` 指向 EPUBCheck 发行包中的 `epubcheck.jar`（保留相邻 `lib/` 目录）。

校验器不可用时仍可正常预览和搜索，但导出修订版会被阻止并返回 `503`。

## 环境变量

| 变量 | 说明 | 默认值 |
| --- | --- | --- |
| `POSTGRES_PASSWORD` | 本地 PostgreSQL 17 首次初始化密码（本地必填；修改不会更新已有数据库） | 无 |
| `BOOKLINT_DB_PASSWORD` | 本地应用角色密码，与管理员密码分开 | 本地必填 |
| `DATABASE_URL` | 受限应用连接串 | 本地 Compose 自动注入 |
| `MIGRATE_DATABASE_URL` | 仅迁移服务使用的连接串 | 本地 Compose 自动注入 |
| `BOOKLINT_DB_USER` | 外部数据库中被授权的应用角色名 | `booklint_app` |
| `BOOKLINT_DB_POOL_SIZE` | 每个应用进程的最大数据库连接数，正整数 | `8` |
| `BOOKLINT_PORT` | 宿主机映射端口，变更后重新执行 `docker compose up` 生效 | `18080` |
| `EPUBCHECK_JAR` | 源码模式下指向官方 `epubcheck.jar` | Docker 内置 `5.4.0` |
| `BOOKLINT_ROOT` | 持久化书库根目录，存放原书与租户 CAS 对象库 | Compose 为 `/data`；源码模式未设置 |
| `BOOKLINT_CONFIG_DIR` | 模型配置目录（读取 `settings.toml` 和可选 `BOOKLINT.md`） | Compose 为 `/app/config`；源码模式为 `config` |
| `BOOKLINT_EVAL_CAPTURE` | 本地实验追踪采集等级（由实验框架使用，如 `minimal`、`standard`、`full`） | 未设置 |
| `DEEPSEEK_API_KEY` 等模型密钥 | Compose 预设转发 `DEEPSEEK_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`、`GOOGLE_API_KEY`、`BOOKLINT_MODEL_KEY` | 空 |

测试用环境变量（`TEST_DATABASE_URL`、`BOOKLINT_E2E_PORT`）见[测试与回归](/testing)。

## 资源与解析限制

| 限制项 | 上限 / 说明 |
| --- | --- |
| 单文件上传大小 | `64 MiB`（超限返回 `413`） |
| ZIP 条目数 | `10000` |
| ZIP 解压总量 | `256 MiB` |
| 单个 XML 文档 | `8 MiB` |
| 单本 XML 解析总预算 | `32 MiB` |
| 阅读顺序（spine）条目 | `5000` |
| 正文段落总数 | `150000` |
| 不支持内容 | 加密书籍、签名修改、自定义 XML 实体 |

## 下一步

- 理解版本摘要、三态诊断与预览/提交：[核心概念](/concepts)
- 用样书完整走通一次修复：[端到端修复流程](/guides/repair-workflow)
- 了解升级、备份与恢复：[运维、备份与恢复](/guides/operations)
- 查看 API 与工具参数：[HTTP 接口](/reference/http-api) · [书库工具](/reference/tools)
- 运行本地与端到端测试：[测试与回归](/testing)
