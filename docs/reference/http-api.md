# HTTP 接口

本页列出 `booklint-agent` 的全部 HTTP 路由、请求/响应约定与常见错误状态码。

工具参数细节见 [工作台工具](/reference/tools)，模型侧白名单见 [模型工具适配层](/reference/agent-tools)。

## 通用约定

- 临时阅读、校验与临时工具接口通过请求体直接上传 EPUB 二进制文件。
- 临时工具接口（`/api/dev/tools/{name}`）通过请求头 `X-Tool-Args` 传入 JSON 参数（非 ASCII 字符由前端自动做 Unicode 转义）。
- 已入库书籍通过 `POST /api/books/{book_id}/tools/{name}` 直接以 JSON 请求体传参。
- 租户身份由服务端依赖决定，HTTP 参数和请求头不能切换租户。

## 基础与阅读页接口

`/dev` 保留临时预览用于调试解析和校验；实验框架也会调用 `POST /api/epub/validate` 对比修复前后的诊断。首页持久化上传请使用 `POST /api/books`。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查，返回 `{"service":"booklint-agent","status":"ok"}` |
| `POST` | `/api/epub/inspect` | 严格解析 EPUB，返回版本 SHA-256、元数据与章节纯文本 |
| `POST` | `/api/epub/validate` | 运行 EPUBCheck，返回前 `50` 条错误/警告及总数 |
| `POST` | `/api/epub/revise` | 对单处重复中文逗号（`，`）或句号（`。`）生成修订副本；需通过修改前后两次 EPUBCheck 且无新增警告才允许下载 |

## 开发者工作台接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/dev/tools` | 列出已注册工具的名称、说明和 JSON Schema |
| `POST` | `/api/dev/tools/{name}` | 执行临时工具，返回 `{ result, duration_ms }`（支持 `inspect`、`list`、`read`、`search`、`check`） |

## 持久化书库 API（`/api/books`）

未配置 `BOOKLINT_ROOT` 或工作区尚未初始化时，书库接口返回 `503`。

### 书库列表与批量操作

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/books` | 按 `offset` 分页列出当前租户书目，每页 `30` 本，返回 `items` 和 `next_offset`。条目包含 `book_id`、`title`、`author`、`language`、`created_at`、`last_used`、`current_version`、`size_bytes`（原书字节数） |
| `POST` | `/api/books` | 导入 EPUB 原书字节。`Content-Type` 必须为 `application/epub+zip` 或 `application/octet-stream`（否则 `415`），单文件上限 `64 MiB`（超限 `413`）。返回 `book_id`、`title`、`original_version`、`current_version`；同租户重复导入原书返回已有记录 |
| `POST` | `/api/books/export` | 批量导出。请求体 `{"book_ids":["…"]}`（`1`–`500` 个），去重后单书返回 EPUB、多书返回 `books.zip`，打包上限 `256 MiB`（超限返回 `413`） |
| `POST` | `/api/books/delete` | 批量删除。请求体同上，在事务内移除书籍、版本、便签并清理会话默认引用；部分书籍不存在返回 `404`，存在引用该书的活动任务时整批返回 `409`。历史对话和已记录证据保留，底层对象需另行回收 |

### 单书与版本操作

下表路径均以 `/api/books/{book_id}` 为前缀。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/` | 查看章节及正文，可用查询参数 `version` 读取历史版本（容错模式） |
| `GET` | `/versions` | 查看内容版本、父版本、`kind`、`size_bytes`、`size_kind` 与 `current` 标记（按内容去重） |
| `GET` | `/cover` | 读取 EPUB 2 或 3 声明的封面，支持 PNG、JPEG、GIF，上限 `12 MiB`；无可用封面或无法提取时返回 `204` |
| `POST` | `/preview` | 预览批量变更，返回 `base`、`paths`、`changes`，不写入书库 |
| `POST` | `/patches` | 提交整批变更，校验 `expected_version`，成功时额外返回新 `version` |
| `POST` | `/tools/{name}` | 对已入库书籍调用 7 个工具之一（请求体为 JSON 参数），详见 [工作台工具](/reference/tools) |
| `POST` | `/restore` | 传入 `expected_version` 与目标 `version`，切换当前指针（保留历史版本），返回新当前 `version` |
| `GET` | `/download` | 可用 `version` 指定版本；原书原样返回，修订版须通过 EPUBCheck 导出检查 |

::: tip 支持的变更类型
`POST /preview` 和 `POST /patches` 均接受同一套 `Batch` 参数，支持正文替换、源码替换、`create`、`move` 和 `delete` 五类变更。各类字段与约束见 [工作台工具 — `edit`](/reference/tools#edit-—-批量修改预览)。
:::

### 版本号与字节数语义

- 版本号均为 64 位小写十六进制字符串：原书与历史整包版本使用文件 SHA-256，新工作版本使用有序文件清单的 SHA-256。
- 提交或恢复时**必须**使用服务端返回的 `version`，不能对下载文件计算 SHA-256 反推。
- 下载响应头：`X-Book-Version` 标识书库版本，`X-EPUB-SHA256` 用于核对下载字节。
- `size_kind` 为 `archive` 时，`size_bytes` 表示整包字节数；为 `uncompressed` 时表示各文件未压缩字节数之和。

### 预览与提交请求体示例（正文替换）

```json
{
  "expected_version": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "changes": [
    {
      "spine_index": 1,
      "paragraph": 2,
      "start": 2,
      "original": "，，",
      "replacement": "，"
    }
  ]
}
```

- `spine_index` 和 `paragraph` 从 `1` 开始，`start` 从 `0` 开始（Unicode 码点）。
- 每批 `1` 至 `100` 处；每处 `original` 和 `replacement` 最多各 `4096` 个码点，`original` 不能为空。
- 同一批坐标均相对 `expected_version`，按位置逆序应用，提交前会重新读取全书并核对正文。

## 会话与后台任务 API（`/api/sessions`）

未配置 `BOOKLINT_ROOT` 或模型配置文件（`settings.toml`）时，会话接口返回 `503`。

### 快速示例

先创建会话并提交任务（示例使用多书；单书可改传 `book_id`）：

```sh
curl -sS -X POST http://127.0.0.1:18080/api/sessions \
  -H "Content-Type: application/json" \
  -d '{"title":"检查目录"}'
```

```sh
curl -sS -X POST http://127.0.0.1:18080/api/sessions/<session_id>/runs \
  -H "Content-Type: application/json" \
  -d '{"book_ids":["<book_id_1>","<book_id_2>"],"mode":"report","prompt":"分别检查两本书的目录"}'
```

收到 `202` 和 `{"id":"<run_id>"}` 后，先请求 `GET /api/sessions/<session_id>/snapshot` 读取 `cursor`（例如 `17`），再订阅 `GET /api/sessions/<session_id>/events?after=17`。

### 会话与引用路由

下表路径均以 `/api/sessions` 为前缀。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/` | 创建会话，请求体 `{"title":"目录检查"}`（最长 `160` 字符），返回 `201` 与 `{"id":"<session_id>"}`。也支持无尾斜线前缀 |
| `GET` | `/` | 列出会话，支持 `?query=` 搜索（取前 `256` 字符），置顶项优先 |
| `GET` | `/{key}` | 获取会话历史及任务详情（`history`）；不存在返回 `404` |
| `PATCH` | `/{key}` | 可分别更新 `title` 和 `pinned`（`boolean`），返回更新后的 `id`、`title`、`pinned` |
| `DELETE` | `/{key}` | 删除会话、任务、检查点与调用明细，返回 `204`；保留已保存的书籍版本和便签 |
| `GET` | `/{key}/snapshot` | 返回同一时点的 `runs`、`cursor`（含 `subtasks`、`decisions`、`questions`、`instructions`、`seen`、`plan` 与 `result`） |
| `GET` | `/{key}/events` | 独立 SSE 事件流，参数 `after`（默认 `0`）；重连时优先使用 `Last-Event-ID` 请求头 |
| `PUT` | `/{key}/references` | 保存会话默认引用，请求体 `{"book_ids":["<book_id>"]}`，返回 `{"selected":["<book_id>"]}`；不扩大已发送任务的访问范围 |
| `GET` | `/library/search` | 按 `query`、`author`、`language`、`offset` 筛选当前租户书目，每页 `30` 本，返回 `ok`、`items` 和 `next_offset` |

### 任务、引导与交付路由

下表路径均以 `/api/sessions` 为前缀。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/{key}/runs` | 提交任务，返回 `202` 与 `{"id":"<run_id>"}`。支持 `book_id` / `book_ids`（互斥）、`prompt`（最长 `16000` 字符）、`mode`（默认 `"report"`）、`autonomy`（默认 `"standard"`）、`request_id`（UUID 去重）、`model_id`、`compression_model_id`、`subagent_model_id`、`preferences`（最长 `4000` 字符） |
| `POST` | `/runs/{key}/messages` | 发送运行中引导或答复问题：`{"message_id":"<UUID>","text":"保留繁体","question_id":"<可选 UUID>"}`。任务已结束、问题已答或编号冲突返回 `409` |
| `PATCH` | `/queue/{key}` | 编辑尚未启动的排队任务：`{"text":"新的要求"}` |
| `POST` | `/queue/{key}/steer/{target}` | 原子将排队项转为同会话、同书、同授权目标任务的引导；原队列项标为 `cancelled` |
| `POST` | `/runs/{key}/{action}` | `action` 支持 `pause`、`resume`、`cancel`（含撤回排队项），返回 `{"status":"…"}` |
| `POST` | `/runs/{key}/references/{token}` | 用户确认本页候选的子集：`{"book_ids":["<book_id>"]}`；传空数组表示取消。请求有效期 `30` 分钟，过期后仍可取消 |
| `GET` | `/runs/{key}/report.md` | 下载已完成任务的逐书 Markdown 报告；结构化数据位于任务 `result.report` |
| `POST` | `/runs/{key}/bundle` | 按报告内非空 `book_ids` 打包交付 ZIP（含 `report.md`、`manifest.json` 及通过校验的 EPUB）。非报告内书籍返回 `409` |

### 关键参数与默认行为

- **`mode`**：`"report"`（API 默认，只检查不写入）或 `"repair"`（允许保存修复）。前端中，产品首页默认开启修复，`/dev` 工作台默认仅检查。
- **`autonomy`**：`"writing"`、`"standard"`（默认）或 `"automatic"`。`book_id` 与 `book_ids` 互斥，同时传入返回 `422`；两者都省略时继承会话默认引用，传 `[]` 时仅允许查书目。
- **运行中引导与提问**：新指令在下次推理前读取，`instructions` 中 `seq` 不大于 `seen` 的消息表示已读。无独立工作时任务进入 `waiting`，所有未答问题收到答复后重新入队；`paused` 状态不会被答复自动唤醒。
- **取消与连带影响**：取消已开始的任务会暂停后续排队任务，错误标记为 `predecessor_cancelled`；取消父任务同时取消仍在排队或执行的子任务。
- **无进展暂停**：主任务因循环保护暂停时，`status` 为 `paused`、`error` 为 `NoProgressError`，服务重启不会自动重试，可手动 `resume` 或 `cancel`。子任务触发时当前轮标记为 `failed`。
- **交付与覆盖统计**：报告的 `elapsed_seconds` 包含排队和等待；`coverage.snapshot` 是证据所属版本，可能早于发布版本。`doubts` 记录模型主动标注的存疑位置与原因。

### SSE 事件流

- 事件编号 `seq` 按会话递增，每条事件包含 `session_id`、`run_id`、`seq`、`kind` 和 `payload`。
- 常见 `kind`：`status`、`message`、`read`、`questions`、`plan`、`tool_start`、`tool_result`、`text_delta`、`text`、`usage`、`subtask`、`references`、`reset`。
- `text_delta` 的 `offset` 按 Unicode 码点计数，仅作草稿展示，最终以持久化结果为准。
- 每个会话保留最近 `512` 条事件，心跳不入库；收到 `reset` 时关闭连接，重新请求 `GET /{key}/snapshot` 并按新游标重连，无需重复提交任务。

### 子任务设置与用量接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/sessions/settings/delegation` | 返回当前租户共享的 `max_children`（默认 `3`）和可用模型 ID 列表 `models` |
| `PUT` | `/api/sessions/settings/delegation` | 提交 `{"max_children":3}` 更新子任务并发上限（允许 `0`–`8` 的整数；`0` 禁用新委派） |
| `GET` | `/api/sessions/usage` | 默认返回最近 `32` 天内创建且有用量的任务（含中断任务）。传 `?session_id=<UUID>` 时仅返回指定会话的全部任务及逐次 `model_calls` |

`model_calls`（迁移 v9 起记录）包含任务与调用 ID、子任务标识、模型池 ID、角色（`main`、`subagent`、`compression`）、起止时间、状态（`started`、`completed`、`cancelled`、`error`）和 `requested_tools`（仅表示模型请求的调用，不代表执行成功）。

用量汇总规则：

- `usage.calls` 按 LangChain 模型调用计数，`roles` 按 `main`、`subagent`、`compression` 分组。
- `missing_calls` 统计缺少输入或输出 Token 的调用数；`input_tokens` / `output_tokens` 要求对应项全部已知，`known_input_tokens` / `known_output_tokens` 仅累计已知值。
- `cache_read`、`cache_creation`、`reasoning` 缺失时为 `null`，不能重复加到总量。按主模型分组时包含子任务和压缩调用，实际账单以模型服务商记录为准。

## 常见错误状态码

| 状态码 | 含义 |
| --- | --- |
| `404` | 未注册的工具名，或不可见的书籍 / 版本 / 会话 / 报告；批量删除时存在找不到的 `book_id` |
| `409` | 书库版本过期、修改区间重叠、删除存在保留引用或活动任务占用、引导/控制状态冲突、候选引用失效，或 `bundle` 含报告外书籍 |
| `413` | 单文件上传超过 `64 MiB`，或批量导出 ZIP 超过 `256 MiB` |
| `415` | `POST /api/books` 未使用 `application/epub+zip` 或 `application/octet-stream` |
| `422` | 参数不符合 JSON Schema、`book_id` 与 `book_ids` 同时传入、模型配置无效、EPUB 无法解析或安全修改校验失败 |
| `429` | 已有 EPUBCheck 校验任务正在执行（单并发保护） |
| `503` | 未配置 `EPUBCHECK_JAR`、未配置 `BOOKLINT_ROOT`、未启用 Agent 调度器、书库暂不可用、Java 调用失败或校验超时（`60` 秒） |
