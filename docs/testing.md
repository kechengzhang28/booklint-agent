# 测试与回归

本页汇总 `booklint-agent` 的所有本地测试、数据库集成测试、Docker 端到端测试和组合回归入口。

## CI 回归范围

PR 按合并结果相对目标分支的差异选择检查，推送到 main 时比较推送前后的提交。改名同时考虑旧路径与新路径。多类改动取并集，具体规则见仓库的 `.github/ci_scope.py`。

| 变更 | 自动检查 |
| --- | --- |
| 根目录 Markdown、Issue 与 PR 模板 | 仅识别改动范围 |
| 文档站（含 `docs/` 下的依赖清单、锁文件和工作区配置） | VitePress 构建 |
| 前端源码 | Biome、Vitest、构建和首页冒烟 |
| 普通后端测试 | 后端全套，含隔离 PostgreSQL |
| Agent、调度、`config/settings.example.toml` | 后端全套与离线评测 |
| 评测代码、其他模型配置 | 离线评测 |
| EPUB、工具、样书等核心改动 | 后端、离线评测及 3 项 Docker 回归，应用入口变动再检查前端 |
| 存储、迁移、书库、工作区 | 核心检查加冷备恢复 |
| 部署、应用及评测依赖清单与锁文件、CI、Docker 测试基础设施或未分类路径 | 全量检查 |

日常 Docker 回归覆盖《灯塔来信》完整修复、混合容器损坏和断链拒绝导出。全量检查运行全部 12 项工具链场景、冷备恢复与外部数据库部署。每周一 UTC 04:17 自动执行，发布前在 GitHub Actions 的 CI 页面选择 main 并点击 Run workflow。所有 CI 检查均不调用在线模型。

## 实验与基准

在仓库根目录操作。若没有 `config/settings.toml`，先复制 `config/settings.example.toml`。公开样书已随仓库提供。以下步骤只校验本地数据，不调用模型。

```sh
uv sync --project evaluation --locked
uv run --project evaluation ruff check evaluation
uv run --project evaluation ruff format --check evaluation
uv run --project evaluation pytest evaluation/tests -q
uv run --project evaluation booklint-eval validate benchmark
```

`smoke` 和 `full` 分别运行 2 个和 11 个功能任务。AI 校对能力统一用 `benchmark` 全量评测，每轮运行 14 本问题版，各自独立会话。真实书籍单独用于最终验证。复跑使用新版实验目录名，旧实验仅供人工查阅。

要运行真实实验，先配置 Docker 和模型。以下命令会发起模型请求，可能产生费用。将实验目录名换成终端输出值。

```sh
uv run --project evaluation booklint-eval run benchmark
uv run --project evaluation booklint-eval status
uv run --project evaluation booklint-eval rerun 实验目录名
```

实验输出保存在 `experiments/<实验编号>/`。查看 `manifest.json` 核对输入与模型，查看 `results.jsonl` 区分完成、失败和超时。完成不等于修复正确。私有书籍仅放在 `cases/real/`，运行数据不提交到 Git。

## 常规本地检查

在仓库根目录按改动选择命令。首页冒烟依赖已构建的前端资源。

```sh
pnpm --dir frontend check
pnpm --dir frontend test
pnpm --dir frontend build

uv run --project backend ruff check backend
uv run --project backend ruff format --check backend
uv run --project backend pytest -q
uv run --project backend python backend/smoke.py
```

## PostgreSQL 集成与存储故障回归

`backend/tests/test_postgres.py` 与 `backend/tests/test_storage_acceptance.py` 中的 live 数据库用例需要配置 `TEST_DATABASE_URL`；未配置时会自动跳过。

::: warning 仅限隔离测试库
测试角色需拥有 `public` 模式的 `CREATE` 权限，且**不能**是超级用户或拥有 `BYPASSRLS`。测试会建表和创建 RLS 策略，切勿指向正在使用的业务数据库。
:::

运行方式：

```sh
TEST_DATABASE_URL=postgresql://<user>:<pass>@localhost/<db> \
  uv run --project backend pytest -q backend/tests/test_storage_acceptance.py
```

覆盖的场景包括：

- **双进程并发 publish**：两个独立进程完成对象写入后同时竞争发布，仅一个成功，另一个返回版本冲突。
- **写入与事务故障注入**：模拟对象写入中断及数据库提交前异常，验证旧版本保持不变且可重试。
- **离线孤立对象回收**：仅在测试专属临时对象库中停写后按同租户全部历史清单计算可达对象，回收已核验的孤立对象后逐版回读。

## Docker 端到端测试（`toolchain_e2e.py`）

需要 Docker Compose。测试自动启动独立的临时 Compose 项目、随机本地端口与临时卷，上传、详情、比较、恢复和下载走产品 HTTP 接口。其余工具与修改由测试通过 Docker exec 在隔离容器中直接调用 Python，使用真实 PostgreSQL 与 EPUBCheck，结束后自动清理资源。

| 命令 | 覆盖内容 |
| --- | --- |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py` | 《灯塔来信》完整工具链端到端测试 |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k delete_stylesheet` | 额外样式表受控删除、引用检查、导出与恢复 |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k repair_css` | CSS 语法修复与首行缩进（`20em` → `2em`）分步修复 |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k mixed` | 两种五错误组合的 Docker 全流程验证 |

冷备与跨实例恢复测试见 [运维、备份与恢复](/guides/operations#验证备份与恢复)（`backend/tests/storage_e2e.py`）。

## 多错误组合回归

测试样本由 `backend/tests/fixtures/mixed_damage.py` 在内存中基于《灯塔来信》`original.epub` 生成，不会改动仓库中的样书文件。

| 入口 | 覆盖范围 | 是否需要 Docker |
| --- | --- | --- |
| `uv run --project backend --locked pytest -q backend/tests/test_mixed_damage.py` | 10 种错误的 45 种两两组合及 10 项同时叠加；同基线搜索、批量修复并逐文件回读 | 否 |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k mixed` | 下述两组五错误组合的预览、拦截、提交、导出和恢复 | 是 |

两组 Docker 组合的关键验证点：

1. **容器错误掩盖导航和样式问题**（缺失 `mimetype`、OPF 路径错误、`spine` 引用错误、目录锚点缺失、CSS 漏冒号）
   - 仅补 `mimetype` 或仅修前两项时，不得产生新版本。
   - 前三项一起修复后 `inspect` 返回 `ready`，但因锚点和 CSS 错误仍须拦截导出。
   - 修复锚点与 CSS 后再复检并导出。
2. **部分章节不可读与排版问题并存**（OPF 章节路径错误、XHTML 闭合标签损坏、目录链接失效、样式表链接失效、段落异常缩进）
   - `inspect` 返回 `partial`，区分资源缺失与 XML 解析失败。
   - 故意传入错误列号时整批被拒绝；修好前四项后 EPUBCheck 虽零报错，仍须按样书基线将普通段落缩进从 `20em` 恢复为 `2em`。

::: info 测试边界
上述回归使用预先给定的正确值验证工具链的定位、应用与拦截能力，**不衡量**模型自主发现和推断修复方案的能力。
:::

## 模型连通性与开发演练（会产生用量）

以下命令会向 `config/settings.toml` 中配置的真实模型发送请求，可能产生费用。运行前请确认根目录 `.env` 已配置对应密钥。

### 1. 模型工具调用探针

验证选定模型能否按规范调用一次工具并原样返回随机码（不读取 EPUB）：

```sh
uv run --project backend --locked --env-file .env python -m booklint.agent.probe --model deepseek
```

- 退出码 `0` 表示通过，`1` 表示执行或校验失败，`2` 表示配置错误。
- 支持 `chatgpt`、`openai`、`anthropic`、`google-genai`、`deepseek`、`ollama` 和 `openai-compatible`。`openai-compatible` 必须显式提供 `base_url`；`chatgpt` 使用本地 OAuth 授权，不配置 `api_key_env` 或 `base_url`；`openai`、`anthropic`、`google-genai` 和 `deepseek` 需填写 `api_key_env`。
- 测试 `chatgpt` 模型时，若已按 Docker 步骤登录，可复用授权卷在容器内运行探针：`docker compose -f compose.yaml -f compose.chatgpt.yaml run --rm --no-deps app python -m booklint.agent.probe --model <id>`；若在宿主机直接运行，需先执行 `uv run --project backend --locked --env-file .env python -m booklint.agent.chatgpt_auth login`（默认读取 `~/.booklint/chatgpt`，可通过 `BOOKLINT_PLAN_DIR` 指定目录）。

### 2. 单书 Agent 开发演练

需同时配置 Java 和 `EPUBCHECK_JAR`。设置 TEST_DATABASE_URL 指向可丢弃的隔离 PostgreSQL 数据库（运行后保留测试记录）。脚本通过正式调度器处理带目录断链的两章样书，验证自主定位、预览、EPUBCheck 复检与回读，不连接用户书库：

```sh
uv run --project backend --locked --env-file .env python backend/tests/live_review.py
```

### 3. 浏览器端到端验收

离线验收使用脚本模型和模拟校验结果，不读取部署模型配置。先构建前端，安装 Chrome 并配置隔离的 TEST_DATABASE_URL。测试角色需要在测试数据库上拥有 CREATE 权限以支持隔离 schema 的升级测试，不应授予超级用户或绕过 RLS 的权限。

```sh
pnpm --dir frontend build
uv run --project backend --locked --with playwright python -m pytest -q backend/tests/offline_browser.py
```

覆盖上传、对话、刷新、断线重连、引导与答复、等待中取消、切换会话、多书部分失败、交付包清单核对、下载与版本恢复。真实 EPUBCheck 另由 Docker 工具链测试覆盖。


在独立的本机测试实例上设置 `BOOKLINT_E2E_PORT` 为实例端口，安装 Chrome 后运行（会在测试实例留下测试书与对话）：

```sh
BOOKLINT_E2E_PORT=18080 uv run --project backend --locked --with playwright python backend/tests/live_browser.py
```

### 4. 循环保护回归（离线）

在隔离 PostgreSQL 库上配置 `TEST_DATABASE_URL` 后，使用自制 EPUB 和脚本模型验证循环拦截、恢复与越权场景（不消耗在线模型额度）：

```sh
TEST_DATABASE_URL=postgresql://<user>:<pass>@localhost/<db> \
  uv run --project backend --locked pytest -q backend/tests/test_guard.py
```

## 检查点测量

配置隔离库 TEST_DATABASE_URL，在 backend 运行 `uv run pytest -s -q tests/measure_checkpoint.py`。使用脚本模型，提交前模拟中断。记录紧凑 UTF-8 JSON 大小、写入次数和重新领取租约至解码完成的耗时，不含模型推理。累计字节表示各次序列化数据量之和，不代表磁盘占用。

| 历史轮数（每轮 4000 字） | 预览数 | 写入次数 | 峰值字节 | 累计字节 | 恢复毫秒 |
| --- | --- | --- | --- | --- | --- |
| 0 | 1 | 5 | 3400 | 10407 | 17.79 |
| 3 | 12 | 27 | 74737 | 1686933 | 328.40 |

本地 PostgreSQL 17 单次观测，同时改变了历史和预览数量，无法单独归因。保留最新完整检查点，后续用相同历史和不同预览次数分离测量后再评估增量存储。
