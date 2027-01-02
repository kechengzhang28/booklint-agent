# 贡献指南

先按 [README](README.md) 安装依赖。每次改动尽量聚焦一个问题，在拉取请求中说明预期行为、测试方式和结果。后端与评测框架各自声明 Python 依赖，共享根目录的 uv Workspace、`uv.lock` 和 `.venv`。修改 Python 依赖后在根目录运行 `uv lock`，使用 `uv sync --all-packages --locked` 安装两个包。仅运行后端时可用 `uv sync --project backend --locked`。Docker 构建只安装后端生产依赖，包含 OpenAI、DeepSeek、Anthropic、Google GenAI 和 Ollama 五个适配器。

## 从 Issue 到发布

1. 发现问题或提出改进时，先搜索已有 [Issues](https://github.com/kechengzhang28/booklint-agent/issues)。已有记录就补充复现证据，否则按模板新建，一项 Issue 跟踪一个可独立验收的问题。
2. 在 Issue 中确认影响版本、复现步骤和验收条件。公开材料使用自制样书或最小示例，移除密钥、私人书名、正文、路径和原始日志。涉及安全漏洞时请私下联系维护者。
3. 采用 [GitHub Flow](https://docs.github.com/zh/get-started/using-github/github-flow)，只长期维护 `main`。从最新的 `main` 创建短期分支，例如 `fix/123-short-title` 或 `feat/123-short-title`。每个 PR 聚焦一个问题，补充必要的回归测试。
4. 向 `main` 发起 PR，按验收条件说明改动和验证结果。完整解决问题时在正文写 `Closes #123`，合并时自动关闭 Issue。仅部分完成或引用时写 `Refs #123`。
5. 审查差异并等待 CI 全部通过，再使用 Squash and merge。合并标题遵循下方提交规范。合并后自动删除远程短期分支，本地切回 `main` 并执行 `git pull --ff-only`。

### 版本发布

`main` 保持可发布，可能包含尚未正式发布的修改。使用 Milestone 规划版本，Issue 关闭表示修复已合并。部署稳定版请使用 [GitHub Releases](https://github.com/kechengzhang28/booklint-agent/releases) 对应的标签。

从最新的 `main` 创建 `chore/release-X.Y.Z`，更新版本号、锁文件和更新日志，列出自上个版本起解决的 Issue。按上述流程合并发布 PR。在 Actions 中对合并后的 main 手动运行 CI，确认全量回归和 Docker 启动检查通过，再在该提交上创建 `vX.Y.Z` 标签和 GitHub Release，关闭对应的 Milestone。保留已发布的标签，不移动或复用。

## 提交信息

采用英文 Conventional Commits，格式为 `type(scope): summary`，作用域可省略。用祈使动词概括实际变化，省略内部路线图编号。复杂变更在标题后空一行，说明动机、兼容性影响或迁移要求。

常用类型包括 `feat`、`fix`、`refactor`、`perf`、`test`、`docs`、`build`、`ci` 和 `chore`。作用域可选用受影响的模块名，例如 `epub`、`agent` 或 `storage`。

```text
fix(epub): preserve fragment identifiers when moving chapters
test(storage): cover concurrent publication across sessions
```

## 提交前检查

按改动范围选择检查，跨模块改动合并各项要求。在仓库根目录执行对应命令，并在 PR 中记录结果与跳过项。

| 改动范围 | 本地检查 |
| --- | --- |
| 根目录说明、模板 | 核对链接与命令 |
| `docs/` | 构建文档 |
| 前端或静态资源挂载 | 前端检查、测试、构建和首页冒烟 |
| 后端、Agent、提示词 | Ruff 与相关 pytest 模块，共享逻辑改动跑后端全套 |
| 评测、样书、模型配置 | 离线评测检查，样书改动同时验证使用它的后端用例 |
| EPUB、存储、部署 | 增加相关集成测试，参见 [Docker 回归范围](docs/testing.md) |

### 前端与首页冒烟

```sh
pnpm --dir frontend check
pnpm --dir frontend test
pnpm --dir frontend build
uv run --project backend --locked python backend/smoke.py
```

### 后端

可在 pytest 命令末尾指定测试文件，省略时运行后端全套。

```sh
uv run --project backend --locked ruff check backend
uv run --project backend --locked ruff format --check backend
uv run --project backend --locked pytest -q
```

前端使用 Biome，可在 frontend 目录运行 `pnpm format`。后端使用 Ruff，可在 backend 目录运行 `uv run ruff format`。

测试使用自制或获准公开的样本。请勿提交私人书稿、凭证、运行日志或生成的静态文件。

## 实验框架与文档检查

回到仓库根目录执行。根目录的 `uv run --project backend pytest -q` 和在 backend 内运行 pytest 都只收集后端测试。实验框架使用独立的测试入口。若缺少 `config/settings.toml`，先复制 `config/settings.example.toml` 到该路径。请勿覆盖已有配置。

```sh
uv sync --project evaluation --locked
uv run --project evaluation --locked ruff check evaluation
uv run --project evaluation --locked ruff format --check evaluation
uv run --project evaluation --locked pytest evaluation/tests -q
uv run --project evaluation --locked booklint-eval validate benchmark
```

pytest 覆盖 smoke、full 和 benchmark。AI 能力评测统一用 benchmark 对 14 本书全量运行，功能测试仍按变更范围执行。以上实验检查不调用外部模型。仅在明确需要真实实验时使用 `run`。本地交接记录、私有书籍和实验输出不要提交。

### 文档

```sh
pnpm --dir docs install --frozen-lockfile
pnpm --dir docs build
```

## 《灯塔来信》HTTP 端到端测试

在仓库根目录运行以下命令，需要 Docker Compose 和 uv。首次构建需要下载镜像与依赖。

```sh
uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py
```

常规 pytest 收集不启动 Docker。CI 根据改动范围并行运行对应的 Docker 测试。测试自动建立独立的 Compose 项目、随机本地端口和临时卷，通过产品 HTTP 接口上传、查看详情、对比、下载和恢复，在容器内直接调用 Python 工具准备修改，使用隔离的 PostgreSQL 和 EPUBCheck，结束时清理测试资源。无需配置个人数据库或模型密钥。

测试根据 expected.json 选择检索词和预期位置，通过 search 和 read 生成补丁，验证预览、重叠拒绝、版本冲突和四种差异视图。下载后逐章比较规范化 XHTML，并检查其余资源保持原样。另有搜索截断、缺失章节与损坏链接阻止导出的用例。此套件验证工具链，不衡量模型自主发现错误的能力。跨租户访问由 test_workspace.py 和 test_postgres.py 覆盖。

## 存储验收

常规测试中的 PostgreSQL 集成用例需要将 `TEST_DATABASE_URL` 指向隔离的测试数据库。使用有建表权限的非超级用户。未配置时，RLS、多进程发布、故障回滚等用例会跳过。

在仓库根目录运行 `uv run --project backend --locked pytest -q backend/tests/storage_e2e.py`，验证停写备份、跨实例还原、历史版本下载与恢复后写入。此测试使用独立的临时 Compose 项目。详见[备份与恢复](docs/guides/operations.md#验证备份与恢复)。

## 文档写作约定

新增或调整功能时，请同步更新 `docs/` 对应页面，并保持面向人类读者可读：

- **按职责归位**：启动、概念、操作指南、参考手册、架构和测试各归其页；不要往现有长段末尾追加电报句。
- **主流程在前**：每个工具或接口先写一句话用途、使用时机和真实请求/响应示例，限制与注意事项集中放在末尾或 `::: warning` / `::: tip` 提示框中。
- **统一代码格式**：工具名、字段名、路径、HTTP 方法、状态码、错误码和环境变量统一使用反引号（如 `` `POST /api/books` ``、`` `spine_index` ``）。
- **控制段落密度**：单段尽量不超过 3 行；多个独立规则优先用列表或表格表达。
- **验证构建**：改动 `docs/` 后运行 `pnpm --dir docs build`，确保 VitePress 无报错、无死链。
