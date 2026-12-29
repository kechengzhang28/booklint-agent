# HTTP 接口

本页列出 `booklint-agent` 的全部 HTTP 路由与常见状态码。工具参数细节见 [工作台工具](/reference/tools)。

## 通用约定

- 临时阅读、校验与工具执行接口通过请求体直接上传 EPUB 二进制文件。
- 临时工具接口（`/api/dev/tools/{name}`）通过请求头 `X-Tool-Args` 传入 JSON 参数（非 ASCII 字符由前端自动做 Unicode 转义）。
- 已入库书籍通过 `POST /api/books/{book_id}/tools/{name}` 直接以 JSON 请求体传参。
- 租户身份由服务端依赖决定，HTTP 参数和请求头不能切换租户。

## 基础与阅读页接口

`/dev` 保留临时预览来调试解析和校验。实验框架也会调用 `POST /api/epub/validate` 对比修复前后的诊断。首页持久化上传请用 `POST /api/books`。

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

### 导入书籍

`POST /api/books` 直接上传 EPUB 字节：

- `Content-Type` 必须为 `application/epub+zip` 或 `application/octet-stream`，否则返回 `415`。
- 单文件上限 `64 MiB`，超限返回 `413`。
- 返回 `book_id`、`title`、`original_version`、`current_version`。
- 同一租户下重复导入相同原书会返回已有记录。

### 书籍与版本操作

下表路径均以 `/api/books/{book_id}` 为前缀。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/` | 查看章节及正文，可用查询参数 `version` 读取历史版本（容错模式） |
| `GET` | `/versions` | 查看内容版本、父版本、种类与字节数（按内容去重） |
| `POST` | `/preview` | 预览批量补丁，返回 `base`、`paths`、`changes`，不保存 |
| `POST` | `/patches` | 确认后提交整批，额外返回新 `version` |
| `POST` | `/tools/{name}` | 对已入库书籍调用 7 个工具之一（请求体为 JSON 参数） |
| `POST` | `/restore` | 传入 `expected_version` 与目标 `version`，切换当前指针（保留历史版本） |
| `GET` | `/download` | 可用 `version` 指定版本；原书原样返回，修订版须通过 EPUBCheck 导出检查 |

### 版本号与字节数语义

- 版本号均为 64 位小写十六进制字符串：原书与历史整包版本使用文件 SHA-256，新工作版本使用有序文件清单的 SHA-256。
- 提交时**必须**使用服务端返回的版本号，不能从下载文件反推。
- 下载响应头：`X-Book-Version` 标识书库版本，`X-EPUB-SHA256` 用于核对下载字节。
- `size_kind` 为 `archive` 时，`size_bytes` 表示整包字节数；为 `uncompressed` 时表示各文件未压缩字节数之和。

### 预览与提交请求体示例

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

## 运行中消息与事件流

以下路径以 `/api/sessions` 为前缀。未配置调度器返回 503。任务绑定发送时的书籍范围、模型与权限。用 `book_id` 指定单书，或用 `book_ids` 指定多书。

例如，先向 `POST /api/sessions` 提交 `{"title":"检查目录"}`，得到 `{"id":"会话 UUID"}`。再调用 `POST /api/sessions/{session}/runs`，其中书籍 ID 来自书库导入响应。

```json
{"book_ids":["书籍 ID 1","书籍 ID 2"],"mode":"report","prompt":"分别检查两本书的目录"}
```

收到 `202` 和 `{"id":"任务 UUID"}` 后，读取 `GET /api/sessions/{session}/snapshot`。若响应的 `cursor` 为 17，则订阅 `GET /api/sessions/{session}/events?after=17`。收到 `reset` 时重新读取快照和游标，无需再次提交任务。

| 请求 | 行为 |
| --- | --- |
| POST / | 提交 `{"title":"目录检查"}` 创建会话，返回 id。也可直接请求无尾斜线的前缀 |
| POST /{session}/runs | 提交 `{"book_id":"书籍 ID","prompt":"检查目录","mode":"report","autonomy":"standard"}`，返回 202 和任务 id。可选 request_id（UUID，用于请求去重）、`model_id`、`compression_model_id`、`subagent_model_id` |
| GET /{session}/snapshot | 返回同一时点的 runs 和 cursor，含问题、答复、指令、已读序号、计划和结果 |
| POST /runs/{run}/messages | 提交 `{"message_id":"客户端生成的 UUID","text":"保留繁体"}` 引导任务。回答问题时另传 question_id。重试复用相同消息编号 |
| PATCH /queue/{run} | 提交 `{"text":"新的要求"}` 编辑尚未启动的排队任务 |
| POST /queue/{run}/steer/{target} | 原子转为同会话同书同授权的目标任务引导，原队列项标为 cancelled |
| POST /runs/{run}/{action} | pause 暂停、resume 恢复、cancel 取消或撤回排队项 |
| GET /{session}/events?after={cursor} | 独立 SSE 连接，自动重连时优先使用 Last-Event-ID |

`mode` 为 report（默认，只检查 EPUB）或 repair（允许保存）。`autonomy` 为 writing、standard（默认）或 automatic。已启动的任务收到新引导后在下次推理前读取，instructions 中 seq 不大于 seen 的消息已读。未处理的新指令会阻止旧决策提交。已结束任务拒绝新引导，状态冲突返回 409。

问题按任务与工具调用去重。Agent 可在提问后继续独立工作。没有独立工作时进入 waiting，释放执行权，所有未答问题收到答复后重新入队。paused 状态不会被答复自动唤醒。取消已开始的任务会暂停已排队的后续任务，错误标记为 predecessor_cancelled。

事件编号按会话递增。事件包括 status、message、read、questions、plan、tool_start、tool_result、text_delta、text 和 usage。每个事件包含 session_id、run_id、seq、kind 和 payload。text_delta 的 offset 按 Unicode 码点计数，仅用于显示草稿。以持久化结果为准。每个会话保留最近 512 条事件，心跳不入库。收到 reset 时关闭连接，重新读取快照并从新游标订阅，不重复提交任务。

## 子任务与并发设置

- `GET /api/sessions/settings/delegation` 返回 max_children 和可用模型 ID 列表 models。通过 `PUT` 同一路径提交 `{"max_children":3}` 更新当前租户共享的子任务执行上限，允许 0 至 8 的整数。主 Agent 不占子任务名额，模型调用仍使用各自的共享并发额度。
- 提交任务时可选 `subagent_model_id`。会话快照中的 subtasks 以 task_id 为键，按运行顺序保存各轮 run_id、状态、范围、模型、摘要、提案编号及用量。decisions 记录提案决策。子任务进度通过 subtask 事件通知。
- 暂停后通过原任务的 resume 接口继续，使用相同的等待目标和检查点。重复委派和决策按工具调用去重。取消父任务会取消仍在排队或执行的子任务。删除父会话同时清理子任务和检查点。

## 常见错误状态码

| 状态码 | 含义 |
| --- | --- |
| `404` | 未注册的工具名，或不可见的书籍 / 版本 |
| `409` | 书库版本过期、修改区间重叠，或删除存在保留引用冲突 |
| `413` | 上传文件超过 `64 MiB` |
| `415` | `POST /api/books` 未使用 `application/epub+zip` 或 `application/octet-stream` |
| `422` | 参数不符合 JSON Schema、EPUB 无法解析，或安全修改校验失败 |
| `429` | 已有 EPUBCheck 校验任务正在执行（单并发保护） |
| `503` | 未配置 `EPUBCHECK_JAR`、未配置 `BOOKLINT_ROOT`、书库暂不可用、Java 调用失败或校验超时（`60` 秒） |


## 多书引用与交付

以下路径相对于 `/api/sessions`。引用列表使用 `{"book_ids":["书籍 ID"]}`。

| 请求 | 行为 |
| --- | --- |
| GET /library/search | 按 query、author、language、offset 筛选当前租户书目，每页 30 本，返回 items 和 next_offset |
| PUT /{session}/references | 保存会话默认引用，不扩大已发送任务的访问范围 |
| POST /{session}/runs | 在原请求中用 book_ids 替代 book_id，两者互斥。省略两者继承默认引用，空数组只允许查书目 |
| POST /runs/{run}/references/{token} | 用户确认本页候选的子集，空数组取消。请求有效期 30 分钟，过期后可取消。通过 references 事件刷新快照 |
| GET /runs/{run}/report.md | 下载已生成的逐书报告。结构化数据位于任务 result.report |
| POST /runs/{run}/bundle | 提交报告内非空书籍 ID 列表，返回 ZIP。重新校验访问权，按记录版本导出可交付 EPUB。report.md 保留完整报告，manifest.json 列出文件和跳过项 |

报告 elapsed_seconds 包含排队和等待。usage 汇总主模型、压缩和子任务，按 roles 区分调用用途，缺失用量为空。coverage.snapshot 是检查证据所属版本，可能早于发布版本。报告无章节声明时不能推断全书完成。


## 无进展暂停

主任务的 status 为 paused 且 error 为 NoProgressError 时，服务重启不会自动重试。用户可以取消，或通过已有 resume 请求从检查点继续。手动恢复清空循环计数，保留已记录的执行结果。子任务触发相同保护时，当前轮状态为 failed，error 为 NoProgressError，summary 标明未完成范围。该轮已记录的模型调用仍计入父任务报告。


## 单书工作区

- GET /api/books 按 offset 分页列出当前租户书目，每页 30 本，返回 items 和 next_offset。未启用 Agent 时也能使用。
- GET /api/books/{book_id}/versions 各条目的 current 表示当前工作版本。恢复时须带 expected_version 防止覆盖并发修改。
- POST /api/books/{book_id}/tools/diff 允许 view 为 source，指定 base、target 和 offset。文本按行对比，长差异分为每段最多 512 个字符。行号从 1 开始，字符偏移从 0 开始。无法读取的资源给出 warning。超大行数采用顺序配对，插入或删除可能使后续多行显示为变动。
- 逐书报告的 doubts 保存模型主动标注的存疑位置和原因。未提供此字段的旧报告仍可打开。

## 产品界面与个人偏好

| 请求 | 行为 |
| --- | --- |
| `GET /api/books` | 书库记录包含创建与最近使用时间、原书字节数和当前版本 |
| `GET /api/books/{book_id}/cover` | 读取 EPUB 2 或 3 声明的封面，支持 JPEG、PNG、GIF，最大 12 MiB。不可用时由前端显示占位封面 |
| `POST /api/books/export` | 请求体为 `{"book_ids":["…"]}`，去重后单书返回 EPUB，多书返回 ZIP，打包上限 256 MiB |
| `POST /api/books/delete` | 同上，事务内删除书籍、版本、便签并移除默认引用。存在占用书籍的活动任务时整批返回 409。历史对话和已记录证据保留，底层文件需另行回收 |
| `GET /api/sessions?query=…` | 搜索对话，优先列出置顶项，查询取前 256 个字符 |
| `PATCH /api/sessions/{key}` | 可分别更新 `title` 和 `pinned` |
| `GET /api/sessions/usage` | 默认返回最近 32 天内创建、有用量记录的任务，包括中断任务。传 session_id 时仅返回当前租户指定会话的全部任务及 model_calls。页面按本地日期展示今天、近 7 天或近 30 天 |

批量导出和删除接受 1 至 500 个书籍 ID。创建任务时可传入 `preferences`（最多 4000 字符），作为本轮用户偏好保存。按主模型分组时，任务总量包含子任务和压缩调用，不能据此推断各供应商的实际账单。

## 模型调用用量

`GET /api/sessions/usage?session_id=<UUID>` 返回各任务的 usage 和 model_calls。迁移 9 起，调用记录包含任务与调用 ID、子任务标识、模型池 ID、角色、起止时间、状态和模型请求的工具名。started 表示尚未收到结束事件，进程中断后也可能保留此状态。completed、cancelled 和 error 描述单次调用，任务状态独立记录。删除对话会删除明细。

usage.calls 按 LangChain 模型调用计数。roles 按 main、subagent、compression 分组。missing_calls 统计缺少输入或输出的调用数。input_tokens 和 output_tokens 分别要求该项完整，known_input_tokens 和 known_output_tokens 仅累计各自已知值。cache_read、cache_creation、reasoning 缺失时为空，不能重复加到总量。旧报告没有逐次明细。
