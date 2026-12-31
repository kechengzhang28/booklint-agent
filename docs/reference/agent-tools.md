# 模型工具适配层

本页列出 `booklint-agent` 面向模型的两层工具面：EPUB 适配层（`booklint.tools.agent`）与后台调度层（`booklint.scheduler`）。

产品操作和内部工具分别见 [HTTP 接口](/reference/http-api) 与 [书库工具](/reference/tools)。

## 一、EPUB 适配层（`booklint.tools.agent`）

由可信调用方在模型 Schema 之外绑定 `BookContext`（租户与书籍）：

- `agent_catalog()` — 返回工具名称、描述和 JSON Schema（底层预览工具定义，运行时按角色适配）。
- `run_agent_tool(book, name, params)` — 校验参数、解析原文锚点并执行工具。

::: warning 写权限隔离
模型清单明确排除 `edit` 和 `commit_edits`，**不具备直接写入书库的权限**。预览通过后的实际提交必须由宿主应用层独立复检后执行。
:::

### 可用工具清单（11 个）

#### 只读工具（6 个）

直接复用书库工具实现：`inspect`、`list`、`read`、`search`、`check`、`diff`。参数说明见 [书库工具](/reference/tools)。

`check` 按需调用。服务端在发布前校验最终修订版，失败时不自动返回模型继续修复。

主 Agent 默认操作当前工作副本。`read(baseline=true)` 可读取任务基准，`diff` 默认比较任务基准和当前草稿。纠错使用普通编辑，不提供模型回滚工具。

#### 编辑与提案工具（每个角色 5 个）

下表是子 Agent 的预览名称。主 Agent 使用对应的 `edit_text`、`edit_source`、`edit_create`、`edit_move`、`edit_delete`。修复模式下成功即写入任务草稿，下一次编辑使用返回的 `version`。仅检查模式隐藏这五个工具和 `apply_proposal`，保留书籍便签工具。最终回复无需预览编号。

统一接收 `expected_version` 和同类操作数组 `changes`（每项无需指定 `op`）：

| 工具名 | 单项参数 | 用途 |
| --- | --- | --- |
| `preview_text` | `spine_index`、`paragraph`、`original`、`replacement`，可选 `start` | 正文替换（优先用于普通校对） |
| `preview_source` | `path`、`line`、`original`、`replacement`，可选 `column` | UTF-8 文本单行源码替换 |
| `preview_create` | `path`、`content` | 新增文本文件 |
| `preview_move` | `path`、`destination` | 移动或重命名并更新引用 |
| `preview_delete` | `path` | 删除无引用文件 |

### 原文锚点解析

- 正文在指定段落内匹配，源码在指定行内匹配。
- 省略偏移（`start` / `column`）且原文唯一命中时，服务端自动补全从 `0` 开始的 Unicode 字符偏移。
- 显式传入偏移时必须与原文完全一致，否则拒绝预览。
- 同一批操作均针对同一版本解析，任一项失败则整批预览失败。

### 返回格式与错误恢复

成功响应：

```json
{ "ok": true, "result": { } }
```

失败响应：

```json
{
  "ok": false,
  "error": {
    "code": "anchor_ambiguous",
    "message": "原文在指定范围内多次出现",
    "next_step": "核对上下文，复制候选的 start 或扩大原文范围。",
    "change_index": 0,
    "candidates": [
      { "start": 3, "before": "…", "after": "…" }
    ],
    "truncated": false
  }
}
```

`change_index` 从 `0` 开始；无法归因到单项时为 `null`。部分错误码会附带额外字段，便于模型自纠。

| 错误码 | 额外字段 | 含义 | 建议下一步 |
| --- | --- | --- | --- |
| `unknown_tool` | — | 调用了白名单外的工具 | 仅使用 `agent_catalog()` 中的工具名 |
| `invalid_arguments` | `field`、`reason` | 参数未通过 Pydantic 校验 | 根据 `field` 和 `reason` 修正输入 |
| `offset_mismatch` | — | 显式偏移与原文不符 | 用 `read` 核对，或省略偏移重试 |
| `anchor_not_found` | — | 指定段落或行内找不到原文 | 用 `search` 重新定位并核对空白/标点 |
| `anchor_ambiguous` | `candidates`、`truncated` | 原文在范围内多次出现（最多返回 `5` 条候选及前后 `24` 字符上下文） | 核对上下文后指定坐标或扩大 `original` |
| `multiline_source` | — | 源码修改跨行 | 按行拆分为多项 |
| `invalid_scope` | — | 目标文件、行或段落不存在/不可读 | 用 `list` 和 `read` 核对 |
| `duplicate_path` | — | 批次中重复指定同一文件 | 合并同一路径的操作 |
| `path_conflict` | — | 目标路径已存在 | 用 `list` 换用未占用路径 |
| `no_change` | — | `original` 与 `replacement` 相同 | 修改 `replacement` 或移除该项 |
| `overlap` | `conflicts_with` | 修改范围重叠 | 合并重叠项后重新预览 |
| `stale_version` | — | 书籍版本已变化 | 用 `inspect` 刷新版本并重新搜索核对整批 |
| `change_conflict` | — | 引用、目标路径或补丁冲突 | 核对引用来源、目标路径和重复修改 |
| `unavailable_target` | — | 目标结构或资源不可用 | 用 `inspect` 和 `list` 核对 |
| `check_unavailable` | `status` | EPUBCheck 未完成（附 HTTP 状态码） | 稍后重试或检查校验服务 |
| `unsafe_operation` | — | 无法安全执行整批操作 | 核对原文、文件类型和包结构，必要时拆分 |
| `not_found` | — | 书籍或版本不可见 | 通知调用方核对书籍与版本 |
| `storage_unavailable` | — | 书库暂不可用 | 停止重试并通知调用方 |

## 二、后台调度层工具（`booklint.scheduler`）

在后台会话运行中，调度器除上述 EPUB 工具外，还会按主/子 Agent 角色与 `autonomy` 模式额外注册以下工具。

中文校对与目录跳转准则保存在独立的 `SKILL.md` 中。服务启动时读取两份固定文件，主、子 Agent 的系统提示词始终包含正文。技能不接受动态路径，也不改变权限。

调度层通过 Pydantic 参数模型为书籍工具声明可选的 `book_id`。任务只授权一本书时可以省略，多书时必须指定。主 Agent 读取时可用 `baseline=true` 查看基准，默认比较基准与工作副本。子 Agent 的读取固定在分配的快照上。

### 任务与便签（`scheduler/task_tools.py`）

| 工具名 | 开放角色 | 说明 |
| --- | --- | --- |
| `update_findings` | 主 Agent | 按书批量记录存疑和未完成事项，仅报告模式也可用 |
| `update_plan` | 主 Agent | 整体更新有序计划步骤（最多 `32` 项），状态取 `pending`、`in_progress`、`completed` |
| `read_notes` | 主 Agent | 按 `book_id` 读取当前书籍的 Markdown 便签与修订号 |
| `edit_notes` | 主 Agent | 对同一便签快照批量替换唯一原文（`original` 为 `null` 表示追加），最多 `100` 项 |
| `write_notes` | 主 Agent | 创建或整体重写便签（创建填 `0`，覆盖须填最新 `expected_revision`） |
| `ask_user` | 主 Agent（非 `automatic` 模式） | 向用户发起提问（最多 `6` 个参考选项，`wait=false` 可继续独立工作） |

### 书库检索、子任务与提案（`scope.py` / `management.py` / `worker.py`）

| 工具名 | 开放角色 | 说明 |
| --- | --- | --- |
| `search_library` | 主 Agent | 按 `query`、`author`、`language`、`offset` 搜索书目；设 `request_access=true` 可请求用户确认本页候选 |
| `delegate_task` | 主 Agent | 异步委派只读检查，传 `book_ids`、`goal`、`scope` 及可选 `context` |
| `send_message` | 主 Agent | 向子任务追加指令；空闲时携带历史重新申请名额 |
| `wait_agent` | 主 Agent | 无独立工作时等待任一指定 `task_ids` 本轮结束；用户引导可提前唤醒 |
| `cancel_task` | 主 Agent | 取消指定子任务（已取消会话不能重启） |
| `apply_proposal` | 主 Agent | 传入 `proposal_id` 和 `items`（`"all"` 或从 1 开始的条目编号数组），原子应用到工作副本。子任务结果自动包含差异和编号 |

新任务按提交时的权限与自主模式选择工具。切换模式不会改变当前任务、追加引导或已排队任务。主 Agent 收到初始并发上限供规划。创建或重新激活子任务时，服务端按最新配置核验。满额返回 `subagent_limit_reached` 和最新的 `max_children`、`active_children`，关闭委派返回 `delegation_disabled`。未获名额的请求不排队。可等待本任务的子任务或直接继续其他工作。

::: info 子 Agent 隔离边界
子 Agent 在独立 LangGraph 中运行，操作冻结快照，**不**继承主对话历史，**不能**修改便签、向用户提问、搜索书库、递归委派、审阅提案或写入书库。
:::

### 任务问题记录

主 Agent 使用 `update_findings(book_id, findings)` 批量维护一本已授权书籍的问题。新增项提供 `type`（`doubt` 或 `incomplete`）、`location`、`reason`。返回的 `ids` 与请求顺序一致。后续传 `id` 和需要修改的字段，传 `status="resolved"` 标记解决。任一项无效时整批不写入，重放同一次调用不会重复新增。

未解决项在上下文压缩或任务恢复后仍提供给主 Agent。问题记录不会写入书籍便签或创建版本。没有问题时无需调用。最终回复可直接使用 Markdown，无需提交章节数组或重新抄写工具记录。
