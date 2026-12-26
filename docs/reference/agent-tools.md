# 模型工具适配层

本页供接入 Agent 编排层时参考。模型侧工具仅在 Python 适配层（`booklint.tools.agent`）中暴露，HTTP 接口仍保留原有名称和参数。

## 入口与权限边界

由可信调用方在模型 Schema 之外绑定 `BookContext`（租户与书籍）：

- `agent_catalog()` — 返回工具名称、描述和 JSON Schema（直接供模型工具定义使用）。
- `run_agent_tool(book, name, params)` — 校验参数、解析原文锚点并执行工具。

::: warning 写权限隔离
模型清单明确排除 `edit` 和 `commit_edits`，**不具备直接写入书库的权限**。预览通过后的实际提交必须由应用层单独处理。
:::

## 可用工具清单（11 个）

### 只读工具（6 个）

直接复用工作台实现：`inspect`、`list`、`read`、`search`、`check`、`diff`。参数说明见 [工作台工具](/reference/tools)。

### 预览工具（5 个）

统一接收 `expected_version` 和同类操作数组 `changes`（每项无需指定 `op`）：

| 工具名 | 单项参数 | 用途 |
| --- | --- | --- |
| `preview_text` | `spine_index`、`paragraph`、`original`、`replacement`，可选 `start` | 正文替换（优先用于普通校对） |
| `preview_source` | `path`、`line`、`original`、`replacement`，可选 `column` | UTF-8 文本单行源码替换 |
| `preview_create` | `path`、`content` | 新增文本文件 |
| `preview_move` | `path`、`destination` | 移动或重命名并更新引用 |
| `preview_delete` | `path` | 删除无引用文件 |

## 原文锚点解析

- 正文在指定段落内匹配，源码在指定行内匹配。
- 省略偏移（`start` / `column`）且原文唯一命中时，服务端自动补全从 `0` 开始的 Unicode 字符偏移。
- 显式传入偏移时必须与原文完全一致，否则拒绝预览。
- 同一批操作均针对同一版本解析，任一项失败则整批预览失败。

## 返回格式与错误恢复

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
    "change_index": 0
  }
}
```

`change_index` 从 `0` 开始；无法归因到单项时为 `null`。

| 错误码 | 含义 | 建议下一步 |
| --- | --- | --- |
| `unknown_tool` | 调用了白名单外的工具 | 仅使用 `agent_catalog()` 中的工具名 |
| `invalid_arguments` | 参数未通过 Pydantic 校验 | 根据 `field` 和 `reason` 修正输入 |
| `offset_mismatch` | 显式偏移与原文不符 | 用 `read` 核对，或省略偏移重试 |
| `anchor_not_found` | 指定段落或行内找不到原文 | 用 `search` 重新定位并核对空白/标点 |
| `anchor_ambiguous` | 原文在范围内多次出现（最多返回 5 条候选及前后文） | 核对上下文后指定坐标或扩大 `original` |
| `multiline_source` | 源码修改跨行 | 按行拆分为多项 |
| `invalid_scope` | 目标文件、行或段落不存在/不可读 | 用 `list` 和 `read` 核对 |
| `duplicate_path` | 批次中重复指定同一文件 | 合并同一路径的操作 |
| `path_conflict` | 目标路径已存在 | 用 `list` 换用未占用路径 |
| `no_change` | `original` 与 `replacement` 相同 | 修改 `replacement` 或移除该项 |
| `overlap` | 修改范围重叠 | 合并重叠项后重新预览 |
| `stale_version` | 书籍版本已变化 | 用 `inspect` 刷新版本并重新搜索核对整批 |
| `change_conflict` | 引用、目标路径或补丁冲突 | 核对引用来源、目标路径和重复修改 |
| `unavailable_target` | 目标结构或资源不可用 | 用 `inspect` 和 `list` 核对 |
| `check_unavailable` | EPUBCheck 未完成 | 稍后重试或检查校验服务 |
| `unsafe_operation` | 无法安全执行整批操作 | 核对原文、文件类型和包结构，必要时拆分 |
| `not_found` | 书籍或版本不可见 | 通知调用方核对书籍与版本 |
| `storage_unavailable` | 书库暂不可用 | 停止重试并通知调用方 |
