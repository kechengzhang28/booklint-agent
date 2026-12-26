# 核心概念

花 3 分钟理解 `booklint-agent` 的 4 个核心设计，后续看工具参数和接口文档会顺畅很多。

## 1. 临时上传 vs 持久化工作副本

`booklint-agent` 有两种使用模式，默认不会替你保存文件：

| 模式 | 入口 | 是否落盘 | 可用工具 |
| --- | --- | --- | --- |
| 临时模式 | 阅读页 `/`、`/dev` 默认上传 | 否（请求结束即丢弃） | `inspect`、`list`、`read`、`search`、`check` |
| 书库模式 | 点击「保存到本地书库」或 `POST /api/books` | 是（PostgreSQL + 对象存储） | 上述 5 项 + `edit`（预览）+ `diff` |

在书库模式中，重复上传**同一本原书**会直接返回已有记录，不会重复导入。

## 2. 两种阅读视角

同一本书可以按两种视角查看，但它们始终指向**同一份工作版本**：

- **正文视角**（`spine_index` / `paragraph` / `start`）：按阅读顺序看章节和段落，适合普通文字校对。`spine_index` 和 `paragraph` 从 `1` 开始，`start` 从 `0` 开始（按 Unicode 码点计数）。
- **源码视角**（`path` / `line` / `column`）：按书内文件路径看 XHTML、CSS、OPF、导航 XML 等文本源码，适合修容器错误、链接、样式和标签。`line` 从 `1` 开始，`column` 从 `0` 开始。

正文搜索命中会同时带出 `path`，方便你在发现异常时立刻切到源码视角排查。

## 3. 版本号与字节数为什么有两种

很多新手第一次调用会疑惑：**为什么下载到的 EPUB 文件 SHA-256 和接口返回的 `version` 不一样？**

原因在于原书和工作版本的存储方式不同：

```text
  上传原书 (original)
    └── 按原始字节整包保存
        ├── version   = 原书 ZIP 文件的 SHA-256
        └── size_kind = "archive"（整包字节数）

  提交修改后的工作版本 (working)
    └── 按书内文件逐个存入 CAS，PostgreSQL 记录有序文件清单（manifest）
        ├── version   = 有序文件清单的 SHA-256
        └── size_kind = "uncompressed"（书内各文件未压缩大小之和）
```

::: warning 不要自己算版本号
- 调用 `edit`、`preview`、`patches` 或 `restore` 时，**必须**传入接口返回的 `version`（不要对下载文件做 `sha256` 反推）。
- 下载响应头会同时提供两个摘要：`X-Book-Version`（书库版本）和 `X-EPUB-SHA256`（实际下载字节的校验值）。
- `size_kind: "uncompressed"` 只反映逻辑内容大小，不代表去重后的实际磁盘占用。
:::

## 4. 三种解析状态（`ready` / `partial` / `container_only`）

`inspect` 返回的 `status` 决定了这本 EPUB 当前能做到哪一步：

| `status` | 含义 | 下一步建议 |
| --- | --- | --- |
| `ready` | 包结构完整，阅读顺序中所有章节都能解析 | 可直接搜索、校对和导出检查 |
| `partial` | 包结构有效，但部分章节缺失或无法解析 | 用 `list(view="exceptions")` 看异常章节，再决定修复 |
| `container_only` | ZIP 安全，但无法建立阅读顺序（`stage` 会标出卡在 `mimetype` / `container` / `package` / `spine`） | 用 `list(view="container")` 和源码工具排查；修复包结构前不能做正文段落编辑 |

::: tip 只有书库模式支持容错导入
独立接口 `POST /api/epub/inspect` 仍然采用严格解析，包结构损坏时会直接返回 `422`。遇到损坏的书，请先导入书库再诊断。
:::

## 5. 为什么必须「先预览，再提交」

`booklint-agent` 故意把修改拆成两步：

```text
  读取与定位 (inspect / list / search / read)
       │
       ▼
  内存预览 (edit 或 /preview)  ── 不写入数据库，不产生新版本
       │  检查 base、paths、changes 与引用影响
       ▼
  显式提交 (POST /patches)     ── 校验 expected_version，写入新版本
       │
       ▼
  复检与导出 (diff / check / GET /download)
```

- **防止误写**：模型侧适配层（`tools/agent.py`）只开放只读工具和 `preview_*` 工具，根本没有提交权限。
- **原子性与乐观锁**：同一批修改全部基于同一个 `expected_version` 解析；只要有一项冲突、原文不符或版本号过期（`409`），整批都不会写入。
- **随时可回退**：原书字节和历史版本都保留在书库中；恢复旧版本（`POST /restore`）只是切换当前指针，不会抹掉已有历史。
