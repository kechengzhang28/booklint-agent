# 端到端修复流程示例（工具链演练）

本页用仓库自带的虚构测试样书 `cases/synthetic/001-lighthouse/samples/input/input.epub`（《灯塔来信 · 问题版》），演示底层工具链从**诊断 → 定位 → 预览 → 提交 → 对比 → 导出**的完整机制。

::: info 定位说明：工具链演练 vs 产品对话
日常使用请在首页通过 Agent 对话发起检查与修复（见 [快速开始](/getting-started#第一次检查)），产品 HTTP 接口不暴露直接提交补丁的入口。本页结合产品 HTTP 接口与容器内 Python 工具调用（`workspace_call.py` / `commit_edits`），用于帮助开发者理解底层补丁流程；运行 `uv run --project backend pytest backend/tests/toolchain_e2e.py -k lighthouse` 可在隔离 Docker 环境复现完整流程。
:::

## 第 1 步：导入书库

通过书库 API 上传 `input.epub`。

```sh
curl -sS -X POST http://127.0.0.1:18080/api/books \
  -H "Content-Type: application/epub+zip" \
  --data-binary @cases/synthetic/001-lighthouse/samples/input/input.epub
```

保存返回的 `book_id` 和 `current_version`。下文的工具参数用于容器内的 Python 调用，示例见 `backend/tests/fixtures/workspace_call.py`。

## 第 2 步：概览书籍状态（`inspect`）

通过 `GET /api/books/<book_id>` 获取详情。

响应节选：

```json
{
  "result": {
    "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
    "title": "灯塔来信 · 问题版",
    "language": "zh-CN",
    "author": "BookLint 样书组",
    "epub_version": "3.0",
    "opf": "EPUB/book.opf",
    "resources": { "total": 10, "xhtml": 8, "css": 1, "images": 1 },
    "size_bytes": 3145923,
    "size_kind": "archive",
    "status": "ready",
    "spine": { "total": 8, "readable": 8, "failed": 0, "skipped": 0 },
    "paragraphs": 155,
    "characters": 5790,
    "exceptions": [],
    "more_exceptions": false
  },
  "duration_ms": 5.33
}
```

这里 `status` 为 `ready`，8 个阅读条目全部可读，记下 `version` 供后续核对。

## 第 3 步：查看章节列表（`list`）

请求体：

```json
{ "view": "spine", "offset": 0, "limit": 2 }
```

响应：

```json
{
  "result": {
    "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
    "view": "spine",
    "offset": 0,
    "total": 8,
    "items": [
      { "spine_index": 1, "title": "封面", "path": "EPUB/cover.xhtml", "paragraphs": 0, "reason": null },
      { "spine_index": 2, "title": "灯塔来信", "path": "EPUB/title.xhtml", "paragraphs": 7, "reason": null }
    ],
    "next_offset": 2
  },
  "duration_ms": 2.04
}
```

`next_offset` 为 `2` 表示还有下一页；为 `null` 时表示已经翻完。

## 第 4 步：定位问题文本（`search`）

假设我们要查找重复的中文逗号 `迎着光举起，，`。

请求体：

```json
{ "query": "迎着光举起，，", "scope": "content", "context_chars": 10 }
```

响应：

```json
{
  "result": {
    "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
    "scope": "content",
    "query": "迎着光举起，，",
    "offset": 0,
    "total": 1,
    "truncated": false,
    "skipped": 0,
    "items": [
      {
        "spine_index": 3,
        "path": "EPUB/ch1.xhtml",
        "paragraph": 6,
        "start": 3,
        "end": 10,
        "original": "迎着光举起，，",
        "context": "我把信迎着光举起，，纸里浮出一条细细的航"
      }
    ],
    "next_offset": null
  },
  "duration_ms": 3.13
}
```

## 第 5 步：回读完整段落确认（`read`）

修改前先回读整段，避免只看片段造成误改。

请求体：

```json
{ "spine_index": 3, "start": 6, "limit": 1 }
```

响应：

```json
{
  "result": {
    "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
    "path": "EPUB/ch1.xhtml",
    "unit": "paragraph",
    "total": 26,
    "items": [
      {
        "number": 6,
        "column": 0,
        "text": "我把信迎着光举起，，纸里浮出一条细细的航线。那是白芦港旧船票的水印。小时候父亲从售票处讨来成捆的废票，用背面教我写字。别人的大字本一页能写八十个字，我的每写十二个就得翻面。"
      }
    ],
    "next": { "start": 7, "column": 0 }
  },
  "duration_ms": 3.55
}
```

确认无误：第 3 条（`EPUB/ch1.xhtml`）第 6 段确实多了一个逗号。

## 第 6 步：预览修改（`edit`）

将 `replacement` 设为 `迎着光举起，`，用内部 `edit` 工具预览。

请求体：

```json
{
  "expected_version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
  "changes": [
    {
      "spine_index": 3,
      "paragraph": 6,
      "start": 3,
      "original": "迎着光举起，，",
      "replacement": "迎着光举起，"
    }
  ]
}
```

预览响应（**尚未写入**）：

```json
{
  "base": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
  "paths": ["EPUB/ch1.xhtml"],
  "changes": [
    {
      "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
      "paragraph": 6,
      "start": 3,
      "original": "迎着光举起，，",
      "replacement": "迎着光举起，",
      "spine_index": 3
    }
  ]
}
```

## 第 7 步：验证提交

测试在隔离容器中将同一份 Batch 交给 `commit_edits`。正常使用时通过 Agent 任务请求修复。

提交成功后返回新版本号 `version`。若当前版本已变化，工作区会抛出 `VersionConflictError`，需刷新版本并重新预览。

## 第 8 步：查看差异（`diff`）

通过 `POST /api/books/<book_id>/compare` 比较两个版本。

```json
{
  "base": "<修改前版本>",
  "target": "<提交返回的新版本>",
  "view": "patch",
  "limit": 5
}
```

逐处视图响应示例（`target` 为示例占位摘要）：

```json
{
  "base": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a",
  "target": "<提交返回的新版本>",
  "view": "patch",
  "offset": 0,
  "total": 1,
  "items": [
    {
      "kind": "patch",
      "path": "EPUB/ch1.xhtml",
      "spine_index": 3,
      "paragraph": 6,
      "start": 9,
      "original": "，",
      "replacement": "",
      "original_length": 1,
      "replacement_length": 0,
      "truncated": false,
      "target_start": 9,
      "coarse": false
    }
  ],
  "next_offset": null
}
```

## 第 9 步：复检并导出修订版

1. 调用 `check` 工具（`{ "severity": "all", "offset": 0, "limit": 20 }`），确认没有新增问题。
2. 下载修订版（须通过 EPUBCheck 导出检查，否则拦截）：

```sh
curl -fL -D - -o revised.epub \
  "http://127.0.0.1:18080/api/books/<book_id>/download"
```

查看响应头中的 `X-Book-Version`（书库版本号）和 `X-EPUB-SHA256`（导出文件校验和）。如果需要回滚，调用 `POST /api/books/<book_id>/restore` 切回原书版本（必须传入当前版本 `expected_version` 和目标版本 `version`）：

```sh
curl -sS -X POST "http://127.0.0.1:18080/api/books/<book_id>/restore" \
  -H "Content-Type: application/json" \
  -d '{
    "expected_version": "<当前工作版本>",
    "version": "1e5548dde866965b45dcf9269e5143778079e5e107281735c08e2ad9fa06b84a"
  }'
```
