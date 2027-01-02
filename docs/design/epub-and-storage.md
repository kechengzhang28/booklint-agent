# EPUB 安全编辑内核、版本存储与关键设计取舍

本页解释 `booklint-agent` 如何在不破坏 XML 结构并保留原书归档与未改动文件原始字节的前提下执行 EPUB 校对修改，如何通过内容寻址（CAS）与 PostgreSQL 乐观锁实现版本化存储，并记录项目最核心的 4 项架构取舍（微型 ADR）。

工具参数与错误码见 [书库工具](/reference/tools) 和 [模型工具适配层](/reference/agent-tools)，系统级不变量见 [后端与项目架构](/architecture#系统硬不变量-代码评审与排障检查表)。

## 1. 正文安全编辑原理（XHTML Run 与锚点回写）

EPUB 章节本质是包含 `<em>`、`<span>`、注脚等内联标签的 XHTML 文档。为让模型按人类阅读视角精准校对、同时避免直接改 XML 源码破坏 DOM，内核采用 **“段落 Run 映射 → 锚点反推 → 逆序回写 → 全书回读”** 的四步闭环（`epub/xhtml.py`、`tools/anchors.py`、`patch.py`）：

```mermaid
flowchart TD
  XHTML["XHTML 章节 DOM<br/>跳过 script / style / template"]:::mmd-client
  Runs["1. 块边界切分与 Run 抽取（epub/xhtml.py）<br/>按 p / h1–h6 / li / br 切段 · 记录 (node, text|tail) 列表"]
  Anchor["2. 原文锚点定位（tools/anchors.py）<br/>省略偏移时全段搜索（含重叠匹配）· 歧义返前 5 候选"]
  Patch["3. 边缘裁剪与逆序回写（patch.py）<br/>裁去相同前后缀 · 拒不安全跨标签 · 逆序写回保原序言"]:::mmd-guard
  Readback["4. 全书回读断言（inspect_book）<br/>重新解析候选 Snapshot · 逐章逐段核对零意外差异"]:::mmd-store

  XHTML --> Runs --> Anchor --> Patch --> Readback
```

### 为什么这套机制能防止把书改坏？

| 机制环节 | 源码实现要点 | 防护的典型事故 |
| --- | --- | --- |
| **块边界与内联 Run 抽取** | `paragraphs(body, runs)` 遍历 DOM，跳过 `script` / `style` / `template`，遇到块级元素（`p`、`div`、`li`、`blockquote`、`h1`–`h6`、`td` 等）或 `<br/>` 切分段落，并将段内相邻文本节点按 `(element, "text" \| "tail")` 收集为有序 Run。 | 避免把跨段落文本拼在一起，同时保留内联标签在 DOM 中的原始归属。 |
| **原文锚点与重叠匹配** | `locate()` 允许模型省略 `start` / `column` 偏移；搜索时从 `pos + 1` 步进以捕获重叠命中（例如在 `"aaa"` 中找 `"aa"` 会检出 2 处），唯一命中自动补全 Unicode 码点偏移，多处命中则返回 `anchor_ambiguous` 及最多 `5` 条前后 `24` 字符上下文候选。 | 避免模型手算字符下标出错，也避免在重复词句上改错位置。 |
| **公共前后缀裁剪** | 修改长度变化时，`_trim_matching_edges()` 先剥离 `original` 与 `replacement` 两侧相同字符，尽量把真实修改收敛进单个 Run。 | 模型传入带上下文的长片段（如包含邻近 `<em>` 边界）时，仍可保留原有内联格式标签。 |
| **跨标签硬拒绝边界** | `_collect_changes()` 检测到真实改动仍跨越多个 Run 且属于**非等长替换**（删除除外）时，直接拒绝整批修改（`跨标签修改需复核`），要求改用 `edit_source`。 | 防止跨标签替换把半个 `<em>` 或脚注链接弄丢或错位。 |
| **逆序应用与原序言保留** | 同批补丁按 `(spine_index, paragraph, start)` 排序后校验无重叠，再**逆序**应用；序列化仅拼回原文件 UTF-8 BOM 与 `<?xml ...?>` 序言（`xml_declaration=False`），且拒绝非 UTF-8 章节和含 `signatures.xml` / `encryption.xml` 的书籍。 | 防止前段长度变化导致后段偏移错位，避免无端改写文件编码声明或破坏签名/加密容器。 |
| **全书回读断言** | 写入内存候选 `Snapshot` 后立即重新调用 `inspect_book(result)`，逐章比对提取出的段落文本与预期结果并确认无新解析警告，不符则整批失败。 | 保证回读出的正文与解析状态在授权修改范围内（该校验针对提取文本与警告，不保证被改章节的 XHTML 逐字节不变，例如 XML 重新序列化可能将未改动的字符引用如 `&#x20;` 规范化为空格）。 |

## 2. 五类受控修改的合批规则

`patch.py` 的 `apply_batch()` 要求单批 `1`–`100` 项且所有偏移基于同一不可变基线版本，同时按风险隔离不同操作的混批权限：

| 修改类型 | 是否可混批 | 核心安全校验 |
| --- | --- | --- |
| **正文替换（`Patch`）** | 仅限同类 | 全书章节无缺失/重复、无重叠范围、跨标签与全书回读校验 |
| **源码替换（`SourcePatch`）** | 可与 `CreatePatch` 或 `DeletePatch` 同批 | UTF-8 单行替换、保留原 BOM 与换行符；单文件 `8 MiB`、批次总原文件 `32 MiB`；改后 XML 可解析且不得给原本可读的书引入章节异常 |
| **新增文件（`CreatePatch`）** | 可与 `SourcePatch` 同批 | 禁止覆盖已有路径（含大小写规范化冲突）；`mimetype` 仅允许标准值且置于首位不压缩；`META-INF` 下仅允许补回 `container.xml`；内容 `1`–`65536` 码点 |
| **移动文件（`MovePatch`）** | **必须单独成批** | 禁止移动目录、`mimetype`、`META-INF` 或改扩展名；仅重写受支持的 UTF-8 XML/CSS 静态相对引用并拦截自定义 `base` / `srcset`（脚本动态生成的引用与不支持资源类型不会自动重写）；改后断言阅读顺序与正文不变 |
| **删除文件（`DeletePatch`）** | 仅可与 `SourcePatch` 同批（先应用源码清理引用，再校验删除） | 禁止同批既改又删同一文件；禁止删保留文件、包文档、主导航或 `spine` 章节；仍被保留文档引用时抛出 `DeleteConflictError`（Agent 工具返回 `change_conflict`，区别于 HTTP 层的版本冲突 `409`）；仅从清单移除路径，不擦除共享 CAS 对象 |

## 3. CAS 文件清单、按需打包与乐观锁并发

`epub/snapshot.py`、`storage/cas.py`、`storage/postgres.py` 与 `workspace.py` 协同实现了**零解压落盘**的文件级版本存储：

```mermaid
flowchart TD
  Import["导入原书（workspace.import_book）<br/>整包归档保存 · 拆条目写入租户 CAS"]:::mmd-client
  Snap["内存 Snapshot（epub/snapshot.py）<br/>有序 files 清单 + pending 变更叠加层"]
  Persist["持久化变更对象（ObjectStore.persist）<br/>仅写入 pending 差异字节 · 逐项校验 SHA-256"]
  CASLock["PostgreSQL 乐观锁事务（record_working_version）<br/>UPDATE books WHERE current_version = expected<br/>INSERT book_versions (有序 JSONB manifest) + 发布回执"]:::mmd-guard
  Pack["按需打包与门禁（workspace.export / validate_publication）<br/>原书直出归档 · 修订版拼包（mimetype 首位不压缩）并过 EPUBCheck"]:::mmd-store

  Import --> Snap --> Persist --> CASLock --> Pack
```

### 关键实现细节

- **免疫路径穿越（Zip Slip）**：系统从不将 EPUB 内的任意文件路径解压到宿主机文件系统；每条文件以内容 SHA-256 存入每租户独立的 `disk-objectstore`（`/data/tenants/{tenant}/cas`），首次初始化在临时目录完成并原子 `rename` 防并发初始化竞态。
- **为什么清单存成 JSONB 数组**：PostgreSQL 的 JSONB 对象会自动重排键序，而 EPUB ZIP 条目顺序具有语义（例如 `mimetype` 必须在首位）。`encode(files)` 将清单序列化为有序二维数组 `[[path, digest, size, compression], ...]`，并以紧凑 JSON 的 SHA-256（`identity(files)`）作为工作版本号。
- **写入顺序与崩溃安全**：提交工作版本或任务草稿时，**先写 CAS 对象（内容寻址天生幂等），再开 PostgreSQL 事务推进版本指针**。如果对象写入中断或数据库事务回滚，旧版本指针完全不受影响且可直接重试；若双进程并发提交同一基准版本，PostgreSQL 的 `WHERE current_version = expected_version` 保证仅一方成功，另一方收到 `VersionConflictError`（`409`）。
- **无损回退（`restore`）**：恢复历史版本前先逐条读取核验该版本全部 CAS 对象完好，再通过同一套乐观锁将 `books.current_version` 切回目标版本，历史版本记录与底层共享对象全部保留。

## 4. 关键设计取舍（微型 ADR）

以下 4 条记录解释了项目中最容易让新开发者疑惑的“为什么这样设计”，避免后续重构误拆安全边界：

### ADR-1：为何本地应用采用 PostgreSQL 17 + RLS + CAS，而非 SQLite + 本地文件夹？
- **背景**：后台调度器需要多协程/多进程并发认领任务、续租心跳、与前端 HTTP 请求并发读写，同时要支持外部数据库部署和严格租户边界。
- **决策**：采用 PostgreSQL 17 行级并发锁（`FOR UPDATE SKIP LOCKED`）、事务级 RLS 租户隔离（受限应用角色禁用 `SUPERUSER` / `BYPASSRLS`）以及 `disk-objectstore` CAS。
- **代价与收益**：本地部署增加了数据库与一次性迁移服务，但换来了强事务原子性、零路径穿越风险、文件级自动去重，以及本地 Compose 与外部 PostgreSQL 架构完全一致。

### ADR-2：为何子 Agent 只读冻结快照，不能直接修改任务草稿？
- **背景**：长书校对常需多个子任务并行检查不同章节、样式与目录。
- **决策**：子 Agent 仅在启动时捕获的 `FrozenBook` 上执行 6 个只读工具，产出位置与证据汇报；所有 `edit_*` 统一由主 Agent 在当前工作副本上核实并顺序写入。
- **代价与收益**：主 Agent 需要多做一次精准回读核实，但彻底消除了多子任务并发改书引起的段落偏移冲突、重复改写和跨章决策打架。

### ADR-3：为何拆分为“内存预览 → 任务草稿 → 宿主发布”三层边界？
- **背景**：模型在复杂修复过程中可能需要多轮试错、根据用户中途引导纠偏，或被用户取消任务。
- **决策**：底层 `tools/agent.py` 只提供无副作用内存预览（`preview_*`）；主 Agent 修复模式通过 `edit_*` 写入任务私有 CAS 草稿并记录 `ops` 幂等回执；任务结束锁定 `publishing` 后由宿主统一跑 EPUBCheck 并落盘正式版本。
- **代价与收益**：增加了一层草稿状态管理，但保证了失败或取消的任务绝不污染正式书库，且每本书一次任务至多产生一个通过合规校验的干净版本。

### ADR-4：为何原书整包保存，而工作版本按文件清单 + 按需打包？
- **背景**：导入的 EPUB 可能高达数十 MiB（含高清插图与字体），而一次校对通常只改动几处 XHTML 或 CSS 文本。
- **决策**：原书按上传原始字节整包保存（同时拆条目进 CAS），工作版本仅保存有序文件清单和变更对象，仅在 `check` 与下载/发布校验时按需在内存打包。
- **代价与收益**：原书与工作版本的版本号计算口径不同（前者为上传整包 SHA-256，后者为有序清单 SHA-256，须以服务端返回的 `version` 为准），同时对应的字节数统计 `size_kind` 也分为 `archive` 与 `uncompressed`；但避免了每次草稿修改重打整包的磁盘与 CPU 放大，版本对比也能直接按清单摘要毫秒级完成。
