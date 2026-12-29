# booklint-agent

在本机管理 EPUB，和 Agent 对话检查或修复一本或多本书。可以先只读检查，再决定是否允许保存。修订后可比较版本、恢复旧版并导出 EPUB。

## 快速启动

准备 Docker Compose。首次部署在仓库根目录生成数据库密码，已有 `.env` 时跳过第一条命令。

```sh
docker run --rm -v "${PWD}:/work" python:3.12-slim python -c "import secrets; open('/work/.env','x').write('POSTGRES_PASSWORD='+secrets.token_hex(32))"
```

使用 Agent 前，将 `config/settings.example.toml` 复制为 `config/settings.toml`，设置默认模型和模型池。把供应商密钥写入 `.env` 中与 `api_key_env` 同名的变量，勿提交这两个文件。容器访问宿主机模型时，请使用能从容器访问的地址。未配置模型时仍可使用书库和开发工具。

```sh
docker compose up -d --build --wait
```

打开 [本地首页](http://127.0.0.1:18080)。当前没有登录功能，请保持本机访问。

1. **书籍管理**　导入 EPUB，选中一本或多本发起对话。首页上传会保存到本地书库。
2. **Agent 对话**　输入「检查目录和正文，先别修改」，选「仅检查」后发送。需要修改时开启「允许修复」，查看任务进度、修改记录及交付物。
3. **验证与实验**　使用 [booklint-eval](evaluation/README.md) 验证公开样书套件、模拟用户操作和复跑本地基准。实际运行会向配置的模型发送内容，可能产生费用。

## 离线验证

已配置模型池后，在仓库根目录执行以下命令。校验配置不会请求模型。

```sh
uv run --project backend --locked pytest -q
uv run --project evaluation --locked pytest evaluation/tests -q
uv run --project evaluation --locked booklint-eval validate smoke
uv run --project evaluation --locked booklint-eval validate full
```

[开发者工作台](http://127.0.0.1:18080/dev) 保留临时阅读、搜索和逐项工具调试。开发环境搭建和 PostgreSQL、Docker 验收见[贡献指南](CONTRIBUTING.md)。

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



<details>
<summary>开发演练与分阶段说明（Phase 3–4.5）</summary>

## Phase 4.5 产品界面

- 在「书籍管理」中切换列表和书架，搜索书名或作者，勾选当前结果即可发起对话、导出或删除。多书导出生成 ZIP。删除会移除书库记录、版本和便签，保留历史对话及其中的证据。原始归档和未引用的内容对象不会立即擦除，目前没有自动回收任务。
- 在侧栏搜索、重命名、置顶或删除对话。切换对话时暂存输入草稿，刷新后草稿丢失。编辑后重发会把内容放回输入框，重新生成使用当前书籍和设置。
- 个人设置中的外观、快捷键、模型选择和自定义指令保存在当前浏览器。新任务使用保存的偏好，模型必须来自部署者配置的模型池。
- 「使用情况」汇总保留对话中的已完成任务。删除对话会影响统计，缺少定价时费用显示未知。对账请以模型服务商记录为准。

## Phase 4 单书校对

配置模型池并启动 Docker 后，点击输入框的「+」上传 EPUB，或输入 @ 引用已入库书籍。书籍管理支持列表与书架视图。首条消息发送时创建会话。默认标准模式允许保存修复，需要禁止写入书籍时点击「允许修复」将其切换为「仅检查」再发送。运行中的引导沿用已提交任务的权限。

任务由后台执行。刷新后从左侧重新打开历史对话查看进度。报告可下载 EPUB、Markdown 或交付包。「查看修改」按报告版本比较源码、正文或资源，恢复前会核对当前版本。恢复不移除版本，历史报告仍对应原来的交付结果。

### 浏览器验收

在独立的本机测试实例上设置环境变量 BOOKLINT_E2E_PORT 为该实例端口，安装 Chrome 后执行 `uv run --project backend --locked --with playwright python backend/tests/live_browser.py`。该脚本向默认模型提交自制测试书，产生模型用量，在测试实例留下书籍和对话，并恢复测试书的原始版本。

## Phase 3.1 模型工具调用验证

在仓库根目录将 [示例配置](config/settings.example.toml) 复制为 `config/settings.toml`。已有配置时保留原文件。设置 `default_model` 或通过 `--model` 指定池中 ID。以 DeepSeek 为例，在根目录 `.env` 添加 `DEEPSEEK_API_KEY`，保留数据库配置。不要提交密钥、本机配置或实例指令。

```sh
uv run --project backend --locked --env-file .env python -m booklint.agent.probe --model deepseek
```

此开发命令会向选定模型发送测试提示和可选的 `config/BOOKLINT.md`，可能产生费用。只提供随机码工具，不读取 EPUB。一次工具调用后模型原样返回随机码才通过。退出码 0 表示通过，1 表示执行或校验失败，2 表示配置错误。报告展示每次请求的输入输出 Token。可填写每百万 Token 的美元单价估算费用，未配置价格或用量缺失时费用为 null，未区分缓存等优惠。

支持 `openai`、`anthropic`、`google-genai`、`deepseek`、`ollama` 和 `openai-compatible`。前四种需填写 `api_key_env` 环境变量名。兼容接口必须显式提供 `base_url`，无密钥时省略 `api_key_env`。Ollama 使用本地服务。每个条目的 `max_concurrency_per_tenant` 为正整数，由后台调度器执行限流。此入口仅用于本地开发，不改变现有 Web 服务启动方式。

## Phase 3.2 单书 Agent 开发演练

配置上述模型池的 default_model、对应密钥、Java 和 EPUBCHECK_JAR 后，在仓库根目录执行：

```sh
uv run --project backend --locked --env-file .env python backend/tests/live_review.py
```

此命令向默认模型发送自制两章样书的工具结果及可选实例指令，会产生模型用量。脚本注入一处目录断链，模型自主检查并选择预览。应用验证预览归属和版本，运行 EPUBCheck 对照复检，通过后才提交工作版本。脚本回读并逐文件比对完好样书，检查原始字节未变。出现不一致时演练失败。临时 CAS 和内存版本索引在演练后丢弃，不连接用户书库。

`review_book` 由调用方绑定单书与授权，默认 report 仅检查。repair 单轮最多采用一个同类预览批次。模型可以放弃存疑修改，不能直接提交补丁。运行结果记录工具名、错误码、模型用量及保存版本。开发演练脚本独立运行。离线测试使用脚本模型并模拟 EPUBCheck，无需密钥或 Java。

## Phase 3.3 持久化会话与后台任务

按 Phase 3.1 配置模型后，执行 `docker compose up -d --build --wait`。Compose 将 config 只读挂载到应用容器，使用自定义密钥变量名时需在 app.environment 显式传入。源码启动需要 BOOKLINT_ROOT 和模型配置文件，缺少任一项时会话接口返回 503。当前仅支持单进程、默认租户，未接入登录，请仅在可信本机使用。使用远程模型时，提示词、相关历史和书籍工具结果会发送给模型服务，可能产生费用。

在工作台将书籍入库后，可以按以下顺序调用 HTTP 接口。两次 POST 各自返回的 id 分别用于 session_id 和 run_id。

| 方法与路径 | 请求体或用途 |
| --- | --- |
| POST /api/sessions | `{"title":"灯塔来信校对"}` |
| POST /api/sessions/{session_id}/runs | `{"book_id":"替换为入库 ID","prompt":"检查目录链接","mode":"report"}`，可选 model_id，返回 202 表示已入队 |
| GET /api/sessions | 列出会话 |
| GET /api/sessions/{session_id} | 查询任务状态、结果和错误 |
| POST /api/sessions/runs/{run_id}/{action} | action 可取 pause、resume、cancel |
| DELETE /api/sessions/{session_id} | 删除会话及任务记录，保留已保存的书籍版本 |

每次任务绑定一本书，默认 report 只检查，repair 允许保存。后续任务使用同会话同书的已完成问答摘要。同会话按入队顺序执行，暂停会阻塞后续任务。不同会话可并行，按租户和模型限制同时调用数。断开 HTTP 连接不影响任务。

PostgreSQL 保存会话、任务和最近一个完整 LangGraph 步骤的检查点。正常停机会重新排队，异常退出后由调度器在租约到期后接管。未完成步骤可能重试并再次产生模型用量。执行报错或连续三次租约过期会暂停，排查后可恢复或取消。工作版本登记与任务完成在同一事务中提交。暂停和取消不会撤销已保存版本。

## Phase 3.4 上下文、计划、便签与内置技能

后台任务可在提交时指定 `compression_model_id`，省略时沿用主模型。模型池的每个条目可配置整数 `context_window`，默认 32768，最小 4096。请按实际模型窗口填写，并为工具定义和回复留出空间。压缩模型可能收到历史对话和工具材料，与主模型共用同一套按模型限流机制。结果中的 `compression_calls` 单独列出摘要用量。

- 会话历史的 `plan` 展示 Agent 通过 `update_plan` 更新的有序步骤。计划不代表实际完成范围。
- 当请求估算超限时，优先把较早的工具结果换成可回读引用，再按需分段生成增量摘要。保留当前用户原话、计划、检查状态、预览编号和最近一组工具调用。长结果用 `read_evidence` 按 ref 和 next 游标回读，每页最多 1200 字符。引用仅在本次任务内有效。
- `read_notes`、`edit_notes`、`write_notes` 操作当前租户、当前书籍的一份 Markdown 便签。局部修改按最新快照校验整批锚点，整体重写必须提供匹配的修订号。便签独立保存，report 模式也可维护。取消任务或删除对话不会撤销便签，导出 EPUB 不包含便签。
- `load_skill` 仅可按名称加载 navigation（目录跳转）和 proofreading（中文校对）。模型只在需要时读取正文，正文离开上下文后可重读。技能无法执行脚本、注册工具或访问其他书籍。

预算采用估算值。摘要失败或无法容纳必要内容时任务暂停，错误分别为 `SummaryError` 或 `ContextBudgetError`。排查模型服务或窗口配置后可恢复任务。完整对话记录不会被摘要覆盖。

## Phase 3.5 运行中交互

打开 `/dev`，选择 EPUB 并保存到本地书库，点击「Agent 对话」新建会话。提交前选择写作、标准或自动模式。默认标准模式仅针对全书重大取舍提问，写作模式也会就歧义和大范围修改提问，自动模式不注册提问工具。三种模式都需要勾选「允许保存修复」才能修改 EPUB。

- 运行中按 Enter 默认引导当前任务，Alt + Enter 排队，Shift + Enter 换行。切换发送方式后，Enter 使用所选方式。排队项可编辑、撤回或在同书、同授权下提前发送。
- 提问可选建议或自由输入。等待答复没有超时，关闭抽屉不停止任务。主动暂停期间答复只记录，点击继续后生效。取消已开始的任务会暂停后续队列。
- 工作台通过独立 SSE 连接接收活动和摘要，重连无需重发消息。刷新后可从会话列表重新打开。文本增量是草稿，请以任务完成后的版本号和结果为准。

详见[运行中消息与事件流](docs/reference/http-api.md#运行中消息与事件流)。

## Phase 3.6 子任务与修改提案

在 `/dev` 的 Agent 对话中展开「子 Agent」。子任务并发上限默认 3，可设置为 0–8，所有会话共享。0 禁用新委派，正在执行的轮次可以完成。可为下一任务单独选择子模型，默认跟随主模型。委派会产生额外模型用量。

主 Agent 可以直接完成任务，也可调用 delegate_task、send_message、wait_agent 和 cancel_task。子任务只能处理父任务绑定的书，独立读取冻结快照、加载技能、生成修改预览。子任务不继承主对话，不能修改便签、向用户提问、递归委派或写入书籍。

主 Agent 用 read_proposal 查看证据与差异，通过 review_proposal 接受、拒绝或暂缓。接受后先更新任务私有工作副本，任务结束时复检有净变化的版本。report 任务拒绝采用修改。接受后若用户补充了要求，主 Agent 须重新核对并明确保留草稿，否则不发布。版本冲突时不会覆盖书库中的其他修改。


## Phase 3.7 多书任务与交付

在 Agent 面板选择引用书籍，或先不选书，让主 Agent 搜索书目。新增引用需要用户勾选确认，即使自动模式也一样。修复任务对获准的书籍可以保存新版本。切换工作台当前书籍不会自动授权。

报告按书展示格式检查、章节覆盖、提案和发布结果。展开可看证据和版本。批量下载使用报告记录的版本，ZIP 内附 Markdown 报告和交付清单。单书失败不回滚其他书的发布。请分别核对格式结果与章节覆盖，格式通过不能证明全文已经校对。

升级需要应用第 7 号数据库迁移。旧书仍可按书名查找，作者和语言仅在新入库时提取。详见[多书接口](docs/reference/http-api.md#多书引用与交付)。


## Phase 3.8 运行保护

后台主任务和子任务在第三次重复同一操作或短序列后提示模型调整策略。继续重复时返回 `no_progress`，连续两次拦截后主任务暂停，工作台显示原因。确认继续会保留对话、工具结果和草稿，从检查点重新计数。子任务仅结束当前轮，主 Agent 可以使用其他证据或重新规划。

保护逻辑比较参数、结果与快照。新章节、分页游标及修改后的复检可继续执行。任务计划、书名、覆盖反馈和子任务报告均作为数据提供，不授予访问权限。图执行上限为 512 步，仍受运行超时约束。

在隔离 PostgreSQL 库上配置 TEST_DATABASE_URL 后，运行 `uv run --project backend --locked pytest -q backend/tests/test_guard.py` 验证循环、恢复与越权场景。测试使用自制 EPUB 和脚本模型，不消耗在线模型额度。


</details>
