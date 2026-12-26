# HTTP 接口与工具

临时阅读、校验与工具执行接口均通过请求体上传 EPUB 二进制文件。临时工具接口通过请求头 `X-Tool-Args` 传入 JSON 参数（非 ASCII 字符由前端自动做 Unicode 转义）。已入库的书籍通过 `POST /api/books/{book_id}/tools/{name}` 直接提交 JSON 参数。

## 基础与阅读页接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查，返回 `{"service":"booklint-agent","status":"ok"}` |
| `POST` | `/api/epub/inspect` | 解析 EPUB 并返回版本 SHA-256、元数据与章节纯文本 |
| `POST` | `/api/epub/validate` | 运行 EPUBCheck，返回前 50 条错误/警告及总数 |
| `POST` | `/api/epub/revise` | 对单处重复中文逗号（`，`）或句号（`。`）生成修订副本；需通过修订前后两次 EPUBCheck 且无新增警告才允许下载 |

## 开发者工作台与工具注册表

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/dev/tools` | 列出已注册工具的名称、说明和 JSON Schema |
| `POST` | `/api/dev/tools/{name}` | 执行指定工具，返回 `{result, duration_ms}` |

打开 <http://127.0.0.1:18080/dev> 可临时调用以下 5 个只读工具，显式入库后还能使用 edit 和 diff。工具耗时仅统计后端函数执行，刷新页面即清空历史记录。

### 1. `inspect`

概览书籍元数据、资源计数、按阅读顺序统计的解析状态、段落数和字符数（Unicode 码点，含空格和标点）。最多返回 5 条异常条目，其余通过 `list` 获取。

```json
{}
```

书库的 `inspect` 返回 `ready`、`partial` 或 `container_only`。最后一种表示无法建立阅读顺序，`stage` 指向失败环节（`mimetype`、`container`、`package` 或 `spine`）。此时可运行 EPUBCheck，或按以下顺序检查原始文件。正文段落编辑仍需有效的包结构。

1. 调用 `list`，传入 `{"view":"container","offset":0,"limit":20}`，列出全部文件，包括未登记在 OPF 中的文件。
2. 调用 `read`，传入 `{"path":"META-INF/container.xml"}` 查看包路径。文件缺失时从列表查找实际 OPF。
3. 调用 `search`，使用 `scope: "source"` 检索源码，可用 `path` 限定目标。

### 2. `list`

分页列出阅读顺序（`spine`）、OPF 清单资源（`resources`）、导航目标（`navigation`）、导航异常（`navigation_issues`）、未读取条目（`exceptions`）或容器文件（`container`），不返回正文。

```json
{ "view": "spine", "offset": 0, "limit": 20 }
```

- `offset` 从 `0` 开始；`limit` 默认 `20`，最大 `50`；`next_offset` 为 `null` 表示末页。
- `spine_index` 始终从 `1` 开始，筛选异常后不重排。
- `resources` 视图仅核对书内文件是否存在，不抓取外链，不能替代 EPUBCheck。

#### 导航目标

工作台选择「导航目标」，或调用 `list` 并传入 `{"view":"navigation","offset":0,"limit":20}`。选择「导航异常」（`navigation_issues`）可排除已验证目标和外链，total 和分页只统计剩余条目。summary 统计所有页的状态，items 按 OPF 清单与文档顺序分页。检查 EPUB 3 导航文档中 nav 内的链接和 EPUB 2 NCX 中的 content 引用。

- path 和 line 定位导航源码，href 是链接值。target 与 fragment 分别是解析后的书内路径和锚点。路径或链接截断时先用 read 回看源码。
- present 表示文件存在且指定的 id 或 xml:id 唯一。missing_file、missing_anchor 和 duplicate_anchor 分别表示文件不存在、锚点不存在或锚点重复。
- external 仅标记外链，不会联网。unsupported_base 表示无法按普通相对路径判断。unreadable_target 表示无法解析目标以检查锚点。
- 未声明导航、导航文件缺失或无法解析时会返回诊断条目。检查沿用 XML 大小限制，最多返回 10,000 条记录，超限会报错。

通过 search 的 source 范围定位原文，用 edit 预览并经确认提交后再次检查导航。此视图不判断目录文字是否与章节对应，也不代替导出前的 EPUBCheck。

### 3. `read`

按 `spine_index` 读取正文段落，或按书内 `path` 读取文本源码（`spine_index` 与 `path` 二选一）。

```json
{ "spine_index": 1, "start": 2, "limit": 3 }
```

```json
{ "path": "META-INF/container.xml", "start": 1, "limit": 10 }
```

- 源码支持 UTF-8（含 BOM）和带 BOM 的 UTF-16，换行统一为 LF，仅限书内文本扩展名且单文件不超过 `8 MiB`。
- 默认最多 `10` 段/行、`4000` 字符，上限 `100` 段/行、`12000` 字符。
- 续读时用返回的 `next.start` 和 `next.column` 覆盖原参数；`column` 为从 `0` 开始的 Unicode 码点偏移。

### 4. `search`

按精确文本（区分大小写、非重叠匹配）搜索正文段落或书内文本源码。每条命中均可用 `read` 复现。

```json
{ "query": "关键词", "scope": "content", "context_chars": 20, "offset": 0, "limit": 20 }
```

- `scope: "content"` 可用 `spine_index` 限定章节，命中返回 `spine_index`、`path`、`paragraph`、`start`、`end`、`original`、`context`。保留旧字段 `match`。
- `scope: "source"` 可用 `path` 限定文件，命中返回 `path`、`line`、`column`、`end_column`、`match`、`context`。
- 禁止 `content` 混用 `path` 或 `source` 混用 `spine_index`。
- 最多收集 `5000` 条命中，超出时 `truncated` 为 `true`；扫描全书时跳过不可读或超限条目并计入 `skipped`。

### 5. `check`

调用 EPUBCheck 执行只读诊断，不触发任何修复。

```json
{ "severity": "all", "offset": 0, "limit": 20 }
```

- 支持按 `severity`（`all` / `fatal` / `error` / `warning`）和 `path`（位置路径精确匹配）筛选，按严重性（`FATAL -> ERROR -> WARNING`）→ 位置 → 错误码稳定排序。
- 返回 `status`（`ok` / `issues_found`）、`summary` 计数、`filtered_total`、`items`、`next_offset` 和 `version`。

## 常见错误状态码

| 状态码 | 含义 |
| --- | --- |
| `404` | 调用了未注册的工具名 |
| `409` | 书库版本过期、修改区间重叠或删除存在保留引用冲突 |
| `413` | 上传文件超过 `64 MiB` |
| `415` | `POST /api/books` 未使用 `application/epub+zip` 或 `application/octet-stream` |
| `422` | 参数不符合 JSON Schema、EPUB 无法解析或安全修改校验失败 |
| `429` | 已有 EPUBCheck 校验任务正在执行（单并发保护） |
| `503` | 未配置 `EPUBCHECK_JAR`、Java 调用失败或校验超时（60 秒） |

## 持久化书库 API

通过 `POST /api/books` 直接上传 EPUB 字节，Content-Type 使用 `application/epub+zip` 或 `application/octet-stream`，上限 64 MiB。保存返回的 `book_id`、`original_version` 和 `current_version`。相同原书在同一租户下重复导入会返回已有记录。

下表以 `/api/books/{book_id}` 为前缀。版本号是 64 位十六进制字符串。上传原书和历史整包版本使用文件 SHA-256，新工作版本使用有序文件清单的 SHA-256。提交时使用服务端返回的版本号，不能从下载文件反推版本。下载响应头 `X-Book-Version` 标识书库版本，`X-EPUB-SHA256` 用于核对下载字节。版本列表及 inspect 中的 size_kind 为 archive 时，size_bytes 表示整包字节数，为 uncompressed 时表示书内各文件未压缩字节数之和。

| 请求 | 作用 |
| --- | --- |
| GET 基础路径 | 查看章节及正文，可用 version 参数读取历史版本 |
| GET /versions | 查看内容版本、父版本、种类与字节数 |
| POST /preview | 返回基线、受影响的资源路径与每处修改，不保存 |
| POST /patches | 确认后提交整批，额外返回新版本号 |
| POST /restore | 传入 expected_version 与目标 version，切换当前指针，保留已有版本 |
| GET /download | 可用 version 指定版本。原书原样返回，修订版必须通过 EPUBCheck 导出检查 |

预览和提交使用相同 JSON。将示例版本替换成当前版本，并根据实际段落填写原文。章节和段落从 1 开始，start 从 0 开始，按 Unicode 码点计数。每批 1 至 100 处，每处原文和替换文本最多各 4096 个码点。原文不能为空。

```json
{
  "expected_version": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "changes": [
    {"spine_index": 1, "paragraph": 2, "start": 2, "original": "，，", "replacement": "，"}
  ]
}
```

同一批坐标均相对原始版本。按位置逆序应用，重新读取全书并核对正文。不可见的书籍或版本返回 404，版本过期或区间重叠返回 409，原文不符或无法安全修改返回 422。失败后先重新读取版本，避免盲目重试。版本列表按内容去重，恢复操作不会额外生成审计记录。

## 模型工具适配层

集成时由调用方绑定书籍和租户，用 `booklint.tools.agent.agent_catalog()` 获取模型说明和参数 Schema，用 `run_agent_tool(book, name, params)` 执行。以下名称仅供 Python 适配层使用，HTTP 接口保持原有名称和参数。模型提示来自工具定义与字段描述，无需把本页传给模型。

模型可以调用六个只读工具 `inspect`、`list`、`read`、`search`、`check`、`diff`。五个预览工具统一接收 `expected_version` 和同类操作数组 `changes`，每项无需指定 `op`。

| 工具 | 每项参数 |
| --- | --- |
| preview_text | spine_index、paragraph、original、replacement，可选 start |
| preview_source | path、line、original、replacement，可选 column |
| preview_create | path、content |
| preview_move | path、destination |
| preview_delete | path |

正文在指定段落内匹配，源码在指定行内匹配。唯一命中会补全从 0 开始的 Unicode 字符偏移。显式坐标必须与原文一致。所有操作针对同一版本解析，整批通过才返回预览。模型不能调用 `edit` 或 `commit_edits`。提交由应用另行处理。

成功响应包含 `ok: true` 和 `result`。失败时读取 `error.code`、`message`、`change_index` 和 `next_step`。索引从 0 开始，无法归因到单项时为 null。例如 `anchor_ambiguous` 最多返回五个候选及前后文，核对后指定坐标重试。遇到 `anchor_not_found` 应重新检索，遇到 `stale_version` 应刷新版本并重新核对整批。

## 工作版本工具

工作台选书后点击「保存到本地书库」。再次导入相同原书会加载已有工作版本。入库后七个工具统一使用 `POST /api/books/{book_id}/tools/{name}`，请求体为 JSON 参数，无需重新上传文件。租户和书籍由调用上下文绑定。返回 `result` 和 `duration_ms`。刷新页面只清空调用历史，不删除书库内容。

### edit

从正文 search 结果取 spine_index、paragraph、start、original，补充 replacement，并用搜索版本作为 expected_version。工作台可点击「带入 edit」，再修改替换文本。旧参数 chapter 和 match 分别作为 spine_index 和 original 的别名，避免同时传入两种写法。使用上面的批量补丁参数，工具只返回预览。先用 read 核对原文，填入当前版本、章节、段落和位置。预览返回 base、paths 和 changes。工作台点击「确认提交到工作副本」后向 `/patches` 发送同一批参数。更改参数后须重新预览。传入 `approved` 等额外参数会返回 422。遇到 409 时刷新工作版本并重新定位。

#### 删除书内文件

在已入库书籍的「全部文件」中选择「准备删除」。工具填入以下参数，预览成功后才会显示带删除数量的确认按钮。

~~~json
{
  "expected_version": "<当前版本>",
  "changes": [{"op":"delete","path":"EPUB/legacy.css"}]
}
~~~

- 只删除明确列出的文件。先在内存中应用同批源码替换，移除指定路径，再检查保留文件。仅被同批删除文件引用的目标可以一起移除。不会自动修改 OPF 或级联删除。
- 收到 409 时先查看响应给出的引用来源。用 `search(scope="source")` 和 `read` 复核，再把清理引用的精确源码替换与 delete 一起预览。同批不得修改待删除文件，也不能混用正文编辑、create 或 move。版本过期时需要重新定位。
- 禁止删除 mimetype、META-INF、包文档、主包声明的导航或阅读顺序中的章节。目录、缺失路径、签名或加密书籍、无法安全解析的引用文档均拒绝处理。扫描覆盖常见 XML 与 CSS 静态引用，并按主 OPF 声明识别无扩展名样式表和 XML 文档。检测到脚本、srcset、自定义基准等不支持的结构时会拒绝删除。
- 批次不得改变包路径、阅读顺序或解析出的正文。任一步失败都不发布新版本。提交后核对 `diff(view="resource")` 的 removed 和 modified 项，再运行 check。原书和历史版本仍能恢复，删除不会清除底层共享对象。

用 `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k delete_stylesheet` 复现《灯塔来信》的样式表删除、复检、导出与恢复。

#### 移动或重命名文件

在书库的「全部文件」结果中选择「移动文件」，填写目标路径后预览。也可以向 edit 传入以下参数。两个路径都从书根目录开始，使用实际文件名，不能预先做 URL 编码。

~~~json
{
  "expected_version": "<当前版本>",
  "changes": [
    {"op":"move","path":"EPUB/ch1.xhtml","destination":"EPUB/Text/Chapter-1.xhtml"},
    {"op":"move","path":"EPUB/book.css","destination":"EPUB/Styles/book.css"}
  ]
}
~~~

移动只与移动同批。每个来源都按原版本定位，目标必须空闲，不覆盖、不交换文件。目录、mimetype、META-INF、扩展名变更、带签名或加密声明的书籍不支持移动。名称冲突返回 409，非法路径或不能安全解析的文档返回 422。

- 先解析原链接，再根据文件和目标的新位置计算相对路径。上例中第一章的样式引用变为 `../Styles/book.css`，目录和 OPF 中的第一章链接也会同步更新。查询参数、片段、纯锚点和外链保留。
- 支持 container.xml 的 full-path、OPF、XHTML、NCX、SMIL、SVG 等 XML 文档中的常用链接属性，以及样式表、style 元素和内联样式中的 CSS url() 与 @import。扫描按扩展名识别 UTF-8 引用文档，单个最多 8 MiB，合计最多 32 MiB。自定义 base 和 srcset 会阻止操作。脚本动态生成的引用不在覆盖范围内。
- `paths` 列出来源、目标和被修改的引用文件。`reference_count` 是更新数量，`references` 按原文件路径列出前 100 处替换，超出时 `references_truncated` 为 true。被重写的 XML 或 CSS 可能发生引号、空白等序列化变化。
- 确认后提交相同批次。用 resource 差异核对旧路径 removed、新路径 added 和引用文件 modified，再检查 navigation 与 EPUBCheck。文件名含空格可能引入 PKG-010 警告并阻止导出，可再重命名为不含空格的路径。

#### 新增文件

在工作台选中 edit，点击「填入缺失的 mimetype」生成预览参数。也可以直接把下面的对象放入 changes 数组。

~~~json
{"op":"create","path":"mimetype","content":"application/epub+zip"}
~~~

新增文件只写入新工作版本。mimetype 必须使用上述精确内容，导出时位于首位且不压缩。META-INF 下仅允许补回 container.xml。其他文件限支持的 UTF-8 文本类型，每个文件内容为 1 至 65,536 个 Unicode 码点。XML 类文件须能解析。

创建可与已有文件的源码替换同批提交，例如补回 XHTML 并修改 OPF 引用。请自行核对清单和导航引用。路径已存在、大小写或规范化后冲突时返回 409。禁止覆盖、越界路径和签名或加密书籍。任一操作失败都不会发布新版本。提交后用 resource 差异视图核对 added 项，再运行 check。

#### 源码替换

从 `search(scope="source")` 取命中的 `path`、`line`、`column`、`match`，补充 `replacement`。行号从 1 开始，列号从 0 开始，按 Unicode 码点计数。以下示例假设原行是 `EPUB/lost.opf`，实际列号以搜索结果为准。

```json
{
  "expected_version": "<搜索返回的版本>",
  "changes": [
    {"path":"META-INF/container.xml","line":1,"column":5,"match":"lost.opf","replacement":"book.opf"}
  ]
}
```

- 仅支持已有 UTF-8 文本文件的单行精确替换。保留原有 BOM 和换行符。单文件最多 8 MiB，一批涉及的原文件合计最多 32 MiB。已有 mimetype 只能修正为标准值。
- 同批可跨文件，所有坐标均对应同一基线。不能混用正文和源码补丁。范围重叠、原文不符、签名或加密声明都会阻止整批写入。
- 修改后的 XML 必须能解析，包结构须恢复到可解析状态。原来可解析的书不能引入新的章节读取异常。导航目标可用 `list` 的 `navigation` 视图复核，CSS 语义仍需另行核对。
- 工作台预览后确认提交。用 `diff(view="resource")` 核对文件范围，重新读取目标源码并运行 `check`。任一版本仅能读取容器时，默认 diff 只列文件变化。

#### CSS 修复演练

在仓库根目录运行 `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k repair_css`。需要 Docker。测试使用《灯塔来信》的内存副本，分两次提交修改。

1. `check` 报告样式表语法错误。按报告路径和行号读取源码，再用 `search` 的 `source` 范围获取精确位置，把 `line-height 1.85` 修正为 `line-height: 1.85`。
2. 此时复检已无报错。针对首行缩进过大的现象，先确认第一章引用 `EPUB/book.css`，再搜索 `text-indent` 并区分选择器。根据完好样书，仅将普通段落的 `20em` 改回 `2em`，保留引用和扉页的零缩进。该值仅适用于本案例。
3. 两次操作都经过预览、提交和回读。用资源差异确认只修改样式表，用段落差异确认正文不变。复检后逐文件比对导出内容与完好样书，并验证损坏的原始上传仍可下载。

### diff

传入 `{}` 对比原书和当前工作版，或传入 base、target 两个版本摘要。offset 默认 0，limit 默认 20，范围 1 至 50。点「填入本次 diff 参数」可比较刚提交前后的版本。分页时沿用响应中的 base、target 和 next_offset，以免其他提交改变比较范围。

用 view 选择比较粒度，切换时将 offset 重置为 0。total 和 next_offset 均针对当前视图。

| view | 内容 |
| --- | --- |
| all（默认） | 资源变化和段落变化。阅读顺序长度或章节路径不一致时只返回资源变化 |
| resource | 按路径比较解压后的资源内容 |
| paragraph | 每个变化段落合并展示，去掉共同前后缀 |
| patch | 按文本对齐结果拆分同一段内的变化，start 与 target_start 分别对应两个版本的码点偏移 |

逐处视图根据两个版本重新计算，连续修改可能合并，重复文字的位置可能有多种等价解释。原始授权范围请查提交时的 changes。共同前后缀以外的两个片段长度乘积超过 100 万时合并显示并标记 coarse。每侧最多展示 256 个码点，truncated 表示有截断。不可见版本返回 404。

## 多种错误同时出现时的回归测试

样本由 `backend/tests/fixtures/mixed_damage.py` 在内存中从《灯塔来信》`original.epub` 生成，仓库里的书籍不变。测试使用预先给定的正确值，验证工具能否定位和应用修复。它不评估模型能否独立推断修复方案。

| 入口 | 覆盖范围 |
| --- | --- |
| `uv run --project backend --locked pytest -q backend/tests/test_mixed_damage.py` | 10 种错误的 45 种两两组合，以及 10 种同时出现。按同一基线搜索、批量修复，再逐文件比较原始内容。无需 Docker。 |
| `uv run --project backend --locked pytest -q backend/tests/toolchain_e2e.py -k mixed` | 通过 Docker、PostgreSQL 和实际 EPUBCheck 验证两种五错误组合。包含预览、拒绝无效提交、历史版本和导出。 |

### 容器错误掩盖导航和样式问题

1. 缺失 mimetype 时，inspect 先报告该阶段。用 container 列表和源码搜索继续检查包路径和阅读顺序。仅补 mimetype 或再修正 OPF 路径都无法恢复阅读顺序，两个不完整批次均不得发布版本。
2. 同批补回 mimetype、修正 container.xml 和 spine 的 idref 后，inspect 返回 ready。此时导航仍有无效锚点，CSS 行高缺少冒号，导出应被拒绝。
3. 用 navigation_issues 和 check 复查，修复锚点与 CSS 后再导出。

### 部分章节不可读与排版问题并存

1. OPF 第二章路径错误，第四章 XHTML 闭合标签损坏。inspect 返回 partial，需区分资源缺失与解析失败。目录另有失效文件链接，第一章的样式表链接也已失效。
2. 故意传入错误列号，验证四处修改均未写入。修正定位后提交，EPUBCheck 已经零报错，正文首行仍缩进 20em。
3. 根据本案例的样书基线恢复到 2em。两组用例都校验文件列表、未压缩内容、mimetype 打包方式以及版本恢复后的下载结果。
