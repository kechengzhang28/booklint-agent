# 内部 EPUB 工具

七项工具供 Agent 适配层和测试使用。Python 调用方通过 `BookContext` 绑定工作区、租户和书籍，按 `TOOLS[name]` 的参数模型校验输入，再调用 `run_tool(book, name, args)`。产品界面使用[专用 HTTP 接口](/reference/http-api)。

::: info 执行与持久化
- 工具耗时（`duration_ms`）仅统计后端函数执行时间。
- 版本比较直接复用 `diff`。预览结果不授予写入权限。
- 面向模型的 Python 工具白名单见 [模型工具适配层](/reference/agent-tools)。
:::

## 只读诊断工具

### `inspect` — 书籍概览

返回元数据、资源计数、按阅读顺序统计的解析状态、段落数和字符数（Unicode 码点，含空格和标点）。

```json
{}
```

- 最多返回 `5` 条异常条目，其余通过 `list` 分页获取。
- 书库的 `inspect` 返回三种状态：`ready`、`partial` 或 `container_only`。
- 当状态为 `container_only` 时，无法建立阅读顺序，`stage` 指向失败环节（`mimetype`、`container`、`package` 或 `spine`）。此时建议按顺序排查：
  1. `list`：`{ "view": "container", "offset": 0, "limit": 20 }`，查看全部文件（含未登记在 OPF 的文件）。
  2. `read`：`{ "path": "META-INF/container.xml" }`，检查包路径；若缺失则从列表定位实际 OPF。
  3. `search`：使用 `scope: "source"` 检索源码，可用 `path` 限定文件。

### `list` — 分页清单与导航检查

分页列出阅读顺序、资源、导航目标或容器文件，不返回正文。

```json
{ "view": "spine", "offset": 0, "limit": 20 }
```

| 参数 | 说明 |
| --- | --- |
| `view` | `spine`（默认）/ `resources` / `navigation` / `navigation_issues` / `exceptions` / `container` |
| `offset` | 从 `0` 开始 |
| `limit` | 默认 `20`，范围 `1`–`50`（`next_offset` 为 `null` 表示末页） |

- `spine_index` 始终从 `1` 开始，筛选异常后不重排。
- `resources` 视图仅核对书内文件是否存在，不抓取外链，不能替代 EPUBCheck。

**导航目标视图（`navigation` / `navigation_issues`）**

检查 EPUB 3 导航文档中的 `nav` 链接与 EPUB 2 NCX 中的 `content` 引用；`navigation_issues` 会过滤掉已验证目标和外链，`summary` 始终统计全部状态。

| `status` | 含义 |
| --- | --- |
| `present` | 文件存在且指定的 `id` 或 `xml:id` 唯一 |
| `missing_file` / `missing_anchor` / `duplicate_anchor` | 目标文件缺失、锚点缺失或锚点重复 |
| `external` | 外链（仅标记，不联网） |
| `unsupported_base` / `unreadable_target` | 无法按普通相对路径判断，或无法解析目标文件以检查锚点 |

::: tip 限制说明
未声明导航、导航文件缺失或无法解析时会返回诊断条目。检查沿用 XML 大小限制，最多返回 `10000` 条记录，超限会报错。该视图不判断目录文字是否与章节对应，也不能代替导出前 EPUBCheck。
:::

### `read` — 读取正文或源码

按 `spine_index` 读取正文段落，或按书内 `path` 读取文本源码（二选一）。

```json
{ "spine_index": 1, "start": 2, "limit": 3 }
```

```json
{ "path": "META-INF/container.xml", "start": 1, "limit": 10 }
```

- 源码支持 UTF-8（含 BOM）和带 BOM 的 UTF-16，换行统一为 LF；仅限文本扩展名，单文件上限 `8 MiB`。
- 默认最多 `10` 段/行、`4000` 字符；上限 `100` 段/行、`12000` 字符。
- 续读时用返回的 `next.start` 和 `next.column` 覆盖原参数（`column` 为从 `0` 开始的 Unicode 码点偏移）。

### `search` — 精确文本搜索

区分大小写、非重叠匹配正文或源码。每条命中结果均可直接用 `read` 复现。

```json
{
  "query": "关键词",
  "scope": "content",
  "context_chars": 20,
  "offset": 0,
  "limit": 20
}
```

| `scope` | 可选限定 | 命中字段 |
| --- | --- | --- |
| `content` | `spine_index` | `spine_index`、`path`、`paragraph`、`start`、`end`、`original`、`context`（保留旧字段 `match`） |
| `source` | `path` | `path`、`line`、`column`、`end_column`、`match`、`context` |

- 禁止 `content` 混用 `path`，或 `source` 混用 `spine_index`。
- 最多收集 `5000` 条命中，超出时 `truncated` 为 `true`；全书扫描跳过不可读或超限条目并计入 `skipped`。

### `check` — EPUBCheck 只读诊断

调用 EPUBCheck 执行合规检查，不修改任何文件。

```json
{ "severity": "all", "offset": 0, "limit": 20 }
```

- 支持按 `severity`（`all` / `fatal` / `error` / `warning`）和 `path`（精确匹配）筛选。
- 按严重性（`FATAL → ERROR → WARNING`）→ 位置 → 错误码稳定排序。
- 返回 `status`（`ok` / `issues_found`）、`summary`、`filtered_total`、`items`、`next_offset` 和 `version`。

## 工作副本工具（需先入库）

### `edit` — 批量修改预览

`edit` 只生成内存预览，返回 `base`、`paths` 和 `changes`。写入由服务端单独授权。

::: warning 授权与版本校验
- 修改参数后必须重新预览。
- 传入 `approved` 等额外字段会返回 `422`。
- 遇到 `409` 时需刷新工作版本并重新定位。
:::

#### 1. 正文替换

默认操作无需填写 `op` 字段。从 `search(scope="content")` 取 `spine_index`、`paragraph`、`start`、`original`，补上 `replacement`。旧字段 `chapter` 和 `match` 作为别名保留，但不要同时传入新旧写法；正文补丁不能与源码或文件操作混批。

正文替换的内部 Batch 示例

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


#### 2. 源码替换

从 `search(scope="source")` 取 `path`、`line`（从 `1` 开始）、`column`（从 `0` 开始）、`match`，补上 `replacement`。

```json
{
  "expected_version": "<搜索返回的版本>",
  "changes": [
    {
      "path": "META-INF/container.xml",
      "line": 1,
      "column": 5,
      "match": "lost.opf",
      "replacement": "book.opf"
    }
  ]
}
```

- 仅支持已有 UTF-8 文本文件的单行精确替换，保留原 BOM 与换行符。
- 单文件上限 `8 MiB`，同批涉及的原文件合计上限 `32 MiB`；已有 `mimetype` 只能修正为标准值。
- 同批可跨文件，不能混用正文与源码补丁。修改后的 XML 必须可解析，包结构须恢复可解析状态，且不能为原本可解析的书引入新的章节异常。

#### 3. 新增文件（`op: "create"`）

补充缺失的 mimetype 文件示例

```json
{ "op": "create", "path": "mimetype", "content": "application/epub+zip" }
```

- `mimetype` 必须使用上述精确内容，导出时置于首位且不压缩；`META-INF` 下仅允许补回 `container.xml`。
- 其他文件限支持的 UTF-8 文本类型，内容长度 `1` 至 `65536` 个 Unicode 码点，XML 类文件必须可解析。
- 可与已有文件的源码替换同批提交（如补回 XHTML 并同步修改 OPF）；路径冲突（含大小写或规范化冲突）返回 `409`。

#### 4. 移动或重命名（`op: "move"`）

移动文件时使用实际文件名，不要预先 URL 编码。

```json
{
  "expected_version": "<当前版本>",
  "changes": [
    { "op": "move", "path": "EPUB/ch1.xhtml", "destination": "EPUB/Text/Chapter-1.xhtml" },
    { "op": "move", "path": "EPUB/book.css", "destination": "EPUB/Styles/book.css" }
  ]
}
```

- 仅能与移动操作同批；目标路径必须空闲，不覆盖、不交换文件。
- 不支持移动目录、`mimetype`、`META-INF`、更改扩展名，或处理带签名/加密声明的书籍。
- 自动基于原始位置解析并重写 XML 常用链接属性（`container.xml`、OPF、XHTML、NCX、SMIL、SVG）与 CSS `url()` / `@import`（含 `style` 元素和内联样式）；查询参数、片段和外链保留。
- 扫描按扩展名识别 UTF-8 引用文档（单文件 `8 MiB`，合计 `32 MiB`）；存在自定义 `base` 或 `srcset` 会阻止操作，脚本动态引用不在覆盖范围内。
- 预览返回 `reference_count` 和最多 `100` 项 `references`（超出时 `references_truncated` 为 `true`）。文件名含空格可能触发 `PKG-010` 警告并阻止导出。

#### 5. 删除书内文件（`op: "delete"`）

删除前请先检查引用和预览结果。

```json
{
  "expected_version": "<当前版本>",
  "changes": [{ "op": "delete", "path": "EPUB/legacy.css" }]
}
```

- 仅删除显式列出的文件，**不会**自动修改 OPF 或级联删除；可与清理引用的源码替换同批预览（先应用源码替换，再检查保留文件引用）。
- 收到 `409` 时先核对响应中的引用来源；同批不能修改待删除文件，也不能混用正文编辑、`create` 或 `move`。
- 禁止删除 `mimetype`、`META-INF`、包文档、主包导航或阅读顺序中的章节；目录、缺失路径、签名/加密书籍、以及包含脚本/`srcset`/自定义基准等不支持结构的文档会被拒绝。
- 批次不得改变包路径、阅读顺序或解析出的正文。删除仅更新版本清单，不清除底层共享对象，历史版本仍可恢复。

### `diff` — 版本差异比较

默认对比原书与当前工作版本，也可传入 `base` 和 `target`。

```json
{ "view": "all", "offset": 0, "limit": 20 }
```

- 分页时应沿用响应返回的 `base`、`target` 和 `next_offset`，避免并发提交影响比较范围。

| `view` | 返回内容 |
| --- | --- |
| `all`（默认） | 资源变化 + 段落变化（阅读顺序长度或章节路径不一致时仅返回资源变化） |
| `resource` | 按路径比较解压后的资源内容 |
| `paragraph` | 合并展示每个变化段落，去掉共同前后缀 |
| `patch` | 按文本对齐拆分段内变化，`start` 与 `target_start` 对应两版本的码点偏移 |
| `source` | 按文本行对比变更资源，长差异按每段最多 `512` 字符拆分；行号从 `1` 开始，字符偏移从 `0` 开始。无法读取的资源附带 `warning`；超大行数采用顺序配对，插入或删除可能让后续多行显示为变动 |

::: info 展示截断与对齐说明
- 逐处视图根据两版本重新计算，连续修改可能合并；原始授权范围请以提交时的 `changes` 为准。
- 共同前后缀以外的两侧长度乘积超过 `1000000` 时会合并展示并标记 `coarse: true`。
- 每侧最多展示 `256` 个码点，超出时 `truncated` 为 `true`。
:::
